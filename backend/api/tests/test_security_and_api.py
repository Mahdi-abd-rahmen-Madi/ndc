import os
from unittest.mock import patch

import requests
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from api.models import CalculationJob, ClientSubscription
from api.tasks import send_job_to_worker
from api.worker_status import WORKER_STATUS_CACHE_KEY
from utils.domain_constants import (
    OPERATORS_WITHOUT_TD,
    STRUCTURE_CASES,
    V_B0_TO_REGION,
    WIND_REGION_VB0,
    normalize_operator,
    normalize_structure_case,
    resolve_sans_plot,
)
from utils.libreoffice import convert_to_pdf
from utils.ndc_hash import compute_ndc_hash
from utils.path_security import safe_media_path, safe_resolve_under


class SecurityAndDomainUtilsTest(SimpleTestCase):
    def test_safe_resolve_under_blocks_traversal_and_absolute_paths(self):
        root = str(settings.MEDIA_ROOT)
        self.assertIsNone(safe_resolve_under(root, "/etc/passwd"))
        self.assertIsNone(safe_resolve_under(root, "../../etc/passwd"))
        self.assertIsNone(safe_resolve_under(root, "../media_sibling/secret.txt"))
        valid = safe_resolve_under(root, "uploads/report.pdf")
        self.assertIsNotNone(valid)
        self.assertTrue(valid.startswith(os.path.realpath(root)))

    def test_safe_media_path_strips_media_url_safely(self):
        self.assertIsNone(safe_media_path("/etc/passwd"))
        self.assertIsNone(safe_media_path("/media/../../settings.py"))
        ok = safe_media_path("/media/uploads/sample.png")
        self.assertIsNotNone(ok)
        self.assertTrue(ok.endswith(os.path.join("uploads", "sample.png")))

    def test_domain_constants_and_operator_normalization(self):
        self.assertEqual(normalize_operator("Bytel"), "bouygues")
        self.assertEqual(normalize_operator("BOUYGUES TELECOM"), "bouygues")
        self.assertEqual(normalize_operator("Orange"), "orange")
        self.assertIn("bouygues", OPERATORS_WITHOUT_TD)
        self.assertIn("orange", OPERATORS_WITHOUT_TD)
        self.assertNotIn("free", OPERATORS_WITHOUT_TD)
        for region, vb0 in WIND_REGION_VB0.items():
            self.assertEqual(V_B0_TO_REGION[vb0], region)

    def test_resolve_sans_plot_and_ndc_hash_determinism(self):
        self.assertTrue(resolve_sans_plot({"rrh_sans_plot": True}, {}, kind="rrh"))
        self.assertFalse(resolve_sans_plot({"rrh_sans_plot": False}, {}, kind="rrh"))

        payload_a = {
            "operateur": "bytel",
            "environment": {"region": 2, "terrain_type": "IIIa", "building_height_m": 20},
            "structure": {"hauteur_mat_m": 4, "mat_principal": "TRON 139x6.3"},
        }
        payload_b = {
            "operateur": "bouygues",
            "environment": {"region": 2, "terrain_type": "IIIa", "building_height_m": 20},
            "structure": {"hauteur_mat_m": 4, "mat_principal": "TRON 139x6.3"},
        }
        self.assertEqual(compute_ndc_hash("antenna", payload_a), compute_ndc_hash("antenna", payload_b))

    def test_structure_case_normalization_serializer_and_hash_isolation(self):
        from api.serializers import CalculationPayloadSerializer

        self.assertEqual(STRUCTURE_CASES, ("cas1", "cas2", "cas3", "cas4"))
        self.assertEqual(normalize_structure_case(None), "cas1")
        self.assertEqual(normalize_structure_case(""), "cas1")
        self.assertEqual(normalize_structure_case("A1"), "cas1")
        self.assertEqual(normalize_structure_case("Cas 2"), "cas2")
        self.assertEqual(normalize_structure_case("C3"), "cas3")
        self.assertEqual(normalize_structure_case("CAS_4"), "cas4")

        base_env = {"region": 2, "terrain_type": "IIIa", "building_height_m": 15}
        base_ant = {"model": "A1", "hauteur_mm": 2100, "largeur_mm": 470, "epaisseur_mm": 210, "poids_kg": 45}

        # Omitted, legacy 'A1', and explicit 'cas1' must hash identically
        p_omitted = {"environment": base_env, "structure": {"hauteur_mat_m": 3}, "antenna_4g": base_ant}
        p_legacy = {"environment": base_env, "structure": {"structure_case": "A1", "hauteur_mat_m": 3}, "antenna_4g": base_ant}
        p_cas1 = {"environment": base_env, "structure": {"structure_case": "cas1", "hauteur_mat_m": 3}, "antenna_4g": base_ant}
        p_cas2 = {"environment": base_env, "structure": {"structure_case": "cas2", "hauteur_mat_m": 3}, "antenna_4g": base_ant}
        p_cas4 = {"environment": base_env, "structure": {"structure_case": "cas4", "hauteur_mat_m": 3}, "antenna_4g": base_ant}

        self.assertEqual(compute_ndc_hash("antenna", p_omitted), compute_ndc_hash("antenna", p_cas1))
        self.assertEqual(compute_ndc_hash("antenna", p_legacy), compute_ndc_hash("antenna", p_cas1))
        self.assertNotEqual(compute_ndc_hash("antenna", p_cas1), compute_ndc_hash("antenna", p_cas2))
        self.assertNotEqual(compute_ndc_hash("antenna", p_cas2), compute_ndc_hash("antenna", p_cas4))

        # Serializer accepts and normalizes valid cases, defaults missing to cas1, rejects unknown
        ser_ok = CalculationPayloadSerializer(data=p_legacy)
        self.assertTrue(ser_ok.is_valid(), ser_ok.errors)
        self.assertEqual(ser_ok.validated_data["structure"]["structure_case"], "cas1")

        ser_default = CalculationPayloadSerializer(data=p_omitted)
        self.assertTrue(ser_default.is_valid(), ser_default.errors)
        self.assertEqual(ser_default.validated_data["structure"]["structure_case"], "cas1")

        p_bad = {"environment": base_env, "structure": {"structure_case": "cas99", "hauteur_mat_m": 3}}
        ser_bad = CalculationPayloadSerializer(data=p_bad)
        self.assertFalse(ser_bad.is_valid())
        self.assertIn("structure_case", str(ser_bad.errors))

    def test_cas2_geometry_serializer_and_templates(self):
        from django.template.loader import render_to_string
        from api.serializers import CalculationPayloadSerializer
        from utils.domain_constants import resolve_antenna_case_geometry

        ant_4g = {"model": "Ant 4G", "hauteur_mm": 2800, "largeur_mm": 500, "epaisseur_mm": 250, "poids_kg": 55}
        ant_5g = {"model": "Ant 5G", "hauteur_mm": 800, "largeur_mm": 500, "epaisseur_mm": 220, "poids_kg": 35}

        # Geometry defaults for Cas 2 (from cas2_template1.docx)
        geom = resolve_antenna_case_geometry({"structure_case": "cas2"}, ant_4g, ant_5g)
        self.assertEqual(geom["structure_case"], "cas2")
        self.assertEqual(geom["main_mast_section"], "TRON 139x6.3")
        self.assertEqual(geom["plot_section"], "TCAR 200x5")
        self.assertEqual(geom["bras_section"], "TCAR 50x5")
        self.assertEqual(geom["bras_length_m"], 0.3)
        self.assertEqual(geom["mast_4g_section"], "TRON 88x3.2")
        self.assertEqual(geom["mast_4g_length_m"], 2.8)
        self.assertEqual(geom["mast_5g_section"], "TRON 88x3.2")
        self.assertEqual(geom["mast_5g_length_m"], 1.0)

        # Serializer preserves Cas 2 fields without stripping them
        payload = {
            "environment": {"region": 2, "terrain_type": "IIIa", "building_height_m": 15, "plot_height_m": 0.3},
            "structure": {
                "structure_case": "cas2",
                "hauteur_mat_m": 4.0,
                "mat_principal": "TRON 139x6.3",
                "plot_metallique": "TCAR 200x5",
                "bras_de_deport": "TCAR 50x5",
                "bras_length_m": 0.3,
                "mast_4g_section": "TRON 88x3.2",
                "mast_4g_length_m": 2.8,
                "mast_5g_section": "TRON 88x3.2",
                "mast_5g_length_m": 1.0,
                "echelle": "Echelle Söll",
            },
            "antenna_4g": ant_4g,
            "antenna_5g": ant_5g,
        }
        ser = CalculationPayloadSerializer(data=payload)
        self.assertTrue(ser.is_valid(), ser.errors)
        s_valid = ser.validated_data["structure"]
        self.assertEqual(s_valid["structure_case"], "cas2")
        self.assertEqual(s_valid["mast_4g_section"], "TRON 88x3.2")
        self.assertEqual(s_valid["mast_4g_length_m"], 2.8)
        self.assertEqual(s_valid["mast_5g_length_m"], 1.0)
        self.assertEqual(s_valid["bras_de_deport"], "TCAR 50x5")
        self.assertEqual(s_valid["echelle"], "Echelle Söll")

        # page_5.html renders 5-row Cas 2 geometry table vs 4-row Cas 1 table
        ctx_base = {
            "plot_diam": "200", "plot_epaisseur": "5", "plot_height_m": "0.3",
            "bras_deport_diam": "50", "bras_deport_epaisseur": "5", "bras_deport_longueur_m": "0.3",
            "mat_4g_diam": "139", "mat_4g_epaisseur": "6.3", "hauteur_mat_m": "4",
            "mat_ant_4g_diam": "88", "mat_ant_4g_epaisseur": "3.2", "mat_ant_4g_longueur_m": "2.8",
            "mat_5g_diam": "88", "mat_5g_epaisseur": "3.2", "mat_5g_longueur_m": "1",
        }
        html_cas2 = render_to_string("ndc/page_5.html", {**ctx_base, "is_cas2": True})
        self.assertIn("Mat antenne 4G", html_cas2)
        self.assertIn("Mat antenne 5G", html_cas2)
        self.assertIn("TRON 88x3.2", html_cas2)
        self.assertIn("2.8", html_cas2)

        html_cas1 = render_to_string("ndc/page_5.html", {**ctx_base, "is_cas2": False})
        self.assertNotIn("Mat antenne 4G", html_cas1)
        self.assertIn("Mat antenne", html_cas1)

        # page_3.html renders concise Cas 2 description and all 5 wind force lines
        html_p3 = render_to_string("ndc/page_3.html", {
            "is_cas2": True,
            "structure_case_label": "Cas 2 – Mât + Plot | Ant. 4G/5G – bras séparés",
            "mat_4g_diam": "139", "mat_4g_epaisseur": "6.3", "mat_4g_longueur": 4000,
            "plot_height_mm": 300, "nombre_secteurs": 1,
            "ant_4g_dims": "2800x500x250", "ant_4g_weight": 55,
            "ant_5g_dims": "800x500x220", "ant_5g_weight": 35,
            "has_echelle": True, "region_vent": "Region 1", "categorie_terrain": "0",
            "hauteur_m": 15, "z_total": 19.5, "vb_m_s": 22, "kr_z": 0.16,
            "cr_z": 1.32, "vm_z": 29.04, "iv_z": 0.12, "qp_z": 95.04,
            "mat_diam_m": 0.139, "fw_mast": 13.21,
            "cf_4g_front": 1.32, "area_4g_front": 1.4, "fw_4g_front": 175.63,
            "cf_4g_lat": 1.66, "area_4g_lat": 0.7, "fw_4g_lat": 110.44,
            "cf_5g_front": 1.05, "area_5g_front": 0.4, "fw_5g_front": 39.92,
            "cf_5g_lat": 1.41, "area_5g_lat": 0.176, "fw_5g_lat": 23.61,
        })
        self.assertIn("d’une hauteur de 300 mm", html_p3)
        self.assertIn("Les forces exercées par le vent", html_p3)
        self.assertIn("175.63 daN", html_p3)
        self.assertIn("110.44 daN", html_p3)
        self.assertIn("39.92 daN", html_p3)
        self.assertIn("23.61 daN", html_p3)

        # page_4.html renders Robot tableau_charges capture when present
        html_p4 = render_to_string("ndc/page_4.html", {
            "tableau_charges_abs": "/tmp/job_662_tableau_charges.png",
            "has_echelle": True,
            "nombre_secteurs": 1,
        })
        self.assertIn("job_662_tableau_charges.png", html_p4)
        self.assertIn("PP : Poids propre", html_p4)
        self.assertIn("CH : Chute d’homme", html_p4)

    def test_libreoffice_empty_input_and_isolated_profile(self):
        self.assertEqual(convert_to_pdf([], "/tmp"), [])
        with patch("utils.libreoffice.subprocess.run") as mock_run:
            convert_to_pdf(["/tmp/nonexistent.rtf"], "/tmp/out_test", timeout=30)
            mock_run.assert_called_once()
            cmd = mock_run.call_args[0][0]
            self.assertTrue(any(arg.startswith("-env:UserInstallation=file://") for arg in cmd))
            self.assertIn("--headless", cmd)


class ApiAuthAndPermissionsTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="client@example.com",
            email="client@example.com",
            password="StrongClientPassword123!",
        )
        self.token = Token.objects.create(user=self.user)
        self.admin = User.objects.create_superuser(
            username="admin@example.com",
            email="admin@example.com",
            password="StrongAdminPassword123!",
        )
        self.admin_token = Token.objects.create(user=self.admin)

    def test_login_rejects_blank_credentials(self):
        resp = self.client.post("/api/auth/login/", {"email": "", "password": ""}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_register_enforces_password_validation(self):
        resp = self.client.post(
            "/api/auth/register/",
            {"email": "new@example.com", "password": "123"},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_calculations_endpoint_requires_authentication(self):
        resp = self.client.get("/api/calculations/")
        self.assertIn(resp.status_code, (401, 403))

    @override_settings(ROBOT_WORKER_API_KEY="test-worker-secret")
    def test_calculation_complete_requires_worker_key_and_is_idempotent_on_quota(self):
        sub = ClientSubscription.objects.create(user=self.user, monthly_quota=10, used_quota=0)
        job = CalculationJob.objects.create(
            user=self.user,
            status="RUNNING",
            credits_consumed=1,
            input_data={"operateur": "orange"},
        )

        # Regular authenticated user cannot spoof worker completion
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")
        forbidden = self.client.post(f"/api/calculations/{job.id}/complete/", {"status": "COMPLETED"}, format="json")
        self.assertEqual(forbidden.status_code, 403)

        # Valid worker key without artifacts is rejected with 422 (artifact hardening guard)
        self.client.credentials(HTTP_X_WORKER_API_KEY="test-worker-secret")
        incomplete = self.client.post(
            f"/api/calculations/{job.id}/complete/",
            {"status": "COMPLETED", "result_data": {"ok": True}},
            format="json",
        )
        self.assertEqual(incomplete.status_code, 422)

        # Valid worker key with complete artifacts succeeds and increments quota exactly once even if retried
        with patch("api.services.validate_calculation_artifacts", return_value=[]), \
             patch("api.views.enqueue_task") as mock_enqueue, \
             patch("api.views._broadcast_calc_progress"), \
             self.captureOnCommitCallbacks(execute=True):
            first = self.client.post(
                f"/api/calculations/{job.id}/complete/",
                {"status": "COMPLETED", "result_data": {"ok": True}},
                format="json",
            )
            self.assertEqual(first.status_code, 200)

            second = self.client.post(
                f"/api/calculations/{job.id}/complete/",
                {"status": "COMPLETED", "result_data": {"ok": True}},
                format="json",
            )
            self.assertEqual(second.status_code, 200)
        self.assertTrue(mock_enqueue.called)

        sub.refresh_from_db()
        self.assertEqual(sub.used_quota, 1)

        job.refresh_from_db()
        self.assertEqual((job.result_data or {}).get("progress", {}).get("percent"), 100)
        self.assertEqual((job.result_data or {}).get("progress", {}).get("stage"), "COMPLETED")

    def test_callback_url_ignored_in_ndc_hash_and_forwarded_to_worker(self):
        base_payload = {
            "operateur": "orange",
            "environment": {"region": 2, "terrain_type": "IIIa", "building_height_m": 20},
            "structure": {"hauteur_mat_m": 4, "mat_principal": "TRON 139x6.3"},
        }
        with_cb = {**base_payload, "_callback_url": "https://api-ndc.heliosys.io"}
        self.assertEqual(compute_ndc_hash("antenna", base_payload), compute_ndc_hash("antenna", with_cb))

        job = CalculationJob.objects.create(
            user=self.user,
            status="PENDING",
            input_data={"_callback_url": "https://api-ndc.heliosys.io", "operateur": "orange"},
        )
        with patch("api.tasks.close_old_connections"), patch("api.tasks.requests.post") as mock_post:
            mock_post.return_value.status_code = 202
            ok = send_job_to_worker(job.id)
            self.assertTrue(ok)
            sent = mock_post.call_args.kwargs["json"]
            self.assertEqual(sent["callback_url"], "https://api-ndc.heliosys.io")
            self.assertEqual(sent["input_data"]["callback_url"], "https://api-ndc.heliosys.io")
            self.assertEqual(sent["input_data"]["django_backend_url"], "https://api-ndc.heliosys.io")
            self.assertNotIn("_callback_url", sent["input_data"])

    @override_settings(ROBOT_WORKER_API_KEY="test-worker-secret")
    def test_worker_status_push_and_read_permissions(self):
        cache.delete(WORKER_STATUS_CACHE_KEY)

        # Unauthenticated GET is rejected
        unauth = self.client.get("/api/worker/status/")
        self.assertIn(unauth.status_code, (401, 403))

        # Regular authenticated user cannot spoof worker status via POST
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")
        forbidden_post = self.client.post("/api/worker/status/", {"status": "IDLE"}, format="json")
        self.assertEqual(forbidden_post.status_code, 403)

        # Worker POST with valid X-Worker-API-Key sets BUSY with queue
        self.client.credentials(HTTP_X_WORKER_API_KEY="test-worker-secret")
        with patch("api.worker_status.broadcast_worker_status") as mock_broadcast:
            busy_resp = self.client.post(
                "/api/worker/status/",
                {"status": "BUSY", "queue_size": 2, "current_job_type": "ANTENNA"},
                format="json",
            )
            self.assertEqual(busy_resp.status_code, 200)
            data = busy_resp.json()
            self.assertEqual(data["state"], "busy")
            self.assertEqual(data["active_jobs"], 1)
            self.assertEqual(data["queue_size"], 2)
            self.assertEqual(data["total_ahead"], 3)
            self.assertTrue(mock_broadcast.called)

            # Authenticated GET reads cached state without probing the worker HTTP endpoint
            self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")
            with patch("api.worker_status.requests.get") as mock_get:
                get_resp = self.client.get("/api/worker/status/")
                self.assertEqual(get_resp.status_code, 200)
                self.assertEqual(get_resp.json()["state"], "busy")
                self.assertEqual(get_resp.json()["queue_size"], 2)
                mock_get.assert_not_called()

            # Worker transitions back to IDLE, then OFFLINE
            self.client.credentials(HTTP_X_WORKER_API_KEY="test-worker-secret")
            idle_resp = self.client.post("/api/worker/status/", {"status": "IDLE", "queue_size": 0}, format="json")
            self.assertEqual(idle_resp.status_code, 200)
            self.assertEqual(idle_resp.json()["state"], "available")
            self.assertEqual(idle_resp.json()["total_ahead"], 0)

            off_resp = self.client.post("/api/worker/status/", {"status": "OFFLINE", "queue_size": 4}, format="json")
            self.assertEqual(off_resp.status_code, 200)
            self.assertEqual(off_resp.json()["state"], "offline")
            self.assertEqual(off_resp.json()["queue_size"], 0)

    def test_worker_status_cold_start_probe_and_offline_on_dispatch_error(self):
        cache.delete(WORKER_STATUS_CACHE_KEY)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")

        with patch("api.worker_status.requests.get", side_effect=requests.exceptions.ConnectTimeout("timed out")) as mock_get:
            resp = self.client.get("/api/worker/status/")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["state"], "offline")
            mock_get.assert_called_once()

        # Seed BUSY first, then simulate dispatch failure -> flips to offline
        with patch("api.worker_status.broadcast_worker_status"):
            from api.worker_status import set_worker_status, get_cached_worker_status

            set_worker_status("BUSY", queue_size=1, source="worker")
            self.assertEqual(get_cached_worker_status()["state"], "busy")

            job = CalculationJob.objects.create(
                user=self.user,
                status="PENDING",
                input_data={"operateur": "orange"},
            )
            with patch("api.tasks.close_old_connections"), patch(
                "api.tasks.requests.post", side_effect=requests.exceptions.ConnectionError("refused")
            ):
                ok = send_job_to_worker(job.id)
                self.assertFalse(ok)
                self.assertEqual(get_cached_worker_status()["state"], "offline")