import json
import hashlib
from typing import Dict, Any

from utils.domain_constants import (
    OPERATORS_WITHOUT_TD,
    normalize_operator,
    normalize_structure_case,
    resolve_lovage_comounts,
    resolve_sans_plot,
    resolve_support_echelle_label,
)

STAGE_HASH_VERSION = "v1"
SUPPORTED_STAGES = ("antenna", "rrh", "rru", "fh", "lovage", "td")

VOLATILE_KEYS = {
    "id", "job_id", "client_id", "client", "project_name", "site_name", "site",
    "user_id", "author", "created_at", "updated_at", "timestamp", "date",
    "inspect_mode", "inspect", "force_recalculate", "bypass_cache", "no_cache",
    "output_docx", "output_pdf", "generate_doc", "csrf_token", "auth", "token",
    "session_id", "status", "priority", "webhook_url",
    "_callback_url", "callback_url", "django_backend_url", "api_base_url"
}

def _has_active_antenna(input_data: Dict[str, Any]) -> bool:
    for key in ("antenna_4g", "antenna_5g"):
        ant = input_data.get(key)
        if isinstance(ant, dict) and any(
            ant.get(f) for f in ("model", "hauteur_mm", "largeur_mm", "epaisseur_mm", "poids_kg", "height_mm", "width_mm")
        ):
            return True
    return False


def detect_calculation_type(input_data: Dict[str, Any]) -> str:
    if not input_data:
        return "antenna"
    if input_data.get("calculation_type"):
        return str(input_data["calculation_type"]).lower().strip()

    has_antenna = _has_active_antenna(input_data)

    # Check active equipment stages in canonical worker execution order:
    # 1. RRH or RRU
    # 2. FH
    # 3. Boîtier de lovage (Zone Technique)
    # 4. Any future registered <kind>_equipment blocks
    rrh_eq = input_data.get("rrh_equipment")
    rru_eq = input_data.get("rru_equipment")
    fh_eq = input_data.get("fh_equipment")
    lovage_eq = input_data.get("boitier_lovage") or input_data.get("lovage_equipment")
    td_eq = input_data.get("td_equipment")
    op = normalize_operator(input_data.get("operateur") or input_data.get("operator"), fallback_site=input_data.get("site"))

    rrh_active = (isinstance(rrh_eq, dict) and bool(rrh_eq.get("enabled"))) or input_data.get("is_rrh") is True
    rru_active = (isinstance(rru_eq, dict) and bool(rru_eq.get("enabled"))) or input_data.get("is_rru") is True
    fh_active = (isinstance(fh_eq, dict) and bool(fh_eq.get("enabled"))) or input_data.get("is_fh") is True
    lovage_active = (isinstance(lovage_eq, dict) and bool(lovage_eq.get("enabled"))) or input_data.get("is_lovage") is True
    td_active = (
        op not in OPERATORS_WITHOUT_TD
        and ((isinstance(td_eq, dict) and bool(td_eq.get("enabled"))) or input_data.get("is_td") is True)
    )

    active_segments = []
    if rrh_active:
        active_segments.append("rrh_sans_plot" if resolve_sans_plot(input_data, kind="rrh") else "rrh")
    elif rru_active:
        active_segments.append("rru_sans_plot" if resolve_sans_plot(input_data, kind="rru") else "rru")

    if fh_active:
        active_segments.append("fh_sans_plot" if resolve_sans_plot(input_data, kind="fh") else "fh")

    if lovage_active:
        active_segments.append("lovage_sans_plot" if resolve_sans_plot(input_data, kind="lovage") else "lovage")

    if td_active:
        active_segments.append("td_sans_plot" if resolve_sans_plot(input_data, kind="td") else "td")

    if active_segments:
        joined = "_and_".join(active_segments)
        return f"antenna_with_{joined}" if has_antenna else joined

    type_str = f"{input_data.get('type_support', '')} {input_data.get('type', '')}".lower()
    if "lovage" in type_str:
        return "lovage_sans_plot" if resolve_sans_plot(input_data, kind="lovage") else "lovage"
    if "td" in type_str.split() and op not in OPERATORS_WITHOUT_TD:
        return "td_sans_plot" if resolve_sans_plot(input_data, kind="td") else "td"
    if "fh" in type_str or "faisceau" in type_str:
        return "fh_sans_plot" if resolve_sans_plot(input_data, kind="fh") else "fh"
    if "rru" in type_str:
        return "rru_sans_plot" if resolve_sans_plot(input_data, kind="rru") else "rru"
    if "rrh" in type_str:
        return "rrh_sans_plot" if resolve_sans_plot(input_data, kind="rrh") else "rrh"

    eq = input_data.get("equipment")
    if eq and isinstance(eq, dict):
        eq_label = f"{eq.get('model', '')} {eq.get('reference', '')}".lower()
        if "fh" in eq_label:
            return "fh_sans_plot" if resolve_sans_plot(input_data, kind="fh") else "fh"
        if "rru" in eq_label or "radio " in eq_label:
            return "rru"
        if "rrh" in eq_label:
            return "rrh"
        if not has_antenna:
            return "rrh"
    return "antenna"

def _normalize(val: Any) -> Any:
    if isinstance(val, dict):
        return {
            str(k).strip().lower(): _normalize(v)
            for k, v in sorted(val.items())
            if str(k).strip().lower() not in VOLATILE_KEYS
        }
    elif isinstance(val, list):
        return [_normalize(x) for x in val]
    elif isinstance(val, float):
        return round(val, 4)
    elif isinstance(val, str):
        cleaned = val.strip()
        if any(prefix in cleaned.upper() for prefix in ["TCAR", "TRON", "IPE", "HEA", "HEB", "UPN", "RRH"]):
            return cleaned.upper()
        return cleaned
    elif isinstance(val, (int, bool)) or val is None:
        return val
    return str(val)

def compute_ndc_hash(calc_type: str, input_data: Dict[str, Any]) -> str:
    normalized_type = str(calc_type).lower().strip()
    data = input_data or {}

    structure = data.get("structure") or {}
    environment = data.get("environment") or {}
    equipment = data.get("equipment") or {}
    antenna_4g = data.get("antenna_4g") or {}
    antenna_5g = data.get("antenna_5g") or {}

    env_keys = ["region", "terrain_type", "building_height_m", "hauteur_batiment", "vb0", "qp_dan"]
    top_env = {k: data[k] for k in env_keys if k in data and k not in environment}
    merged_env = {**top_env, **(environment if isinstance(environment, dict) else {})}

    canonical = {
        "calc_type": normalized_type,
        "structure": _normalize(structure),
        "environment": _normalize(merged_env),
    }

    has_antenna = bool(data.get("antenna_4g") or data.get("antenna_5g"))
    if normalized_type in ("rrh", "rru") or equipment:
        canonical["equipment"] = _normalize(equipment)
    if normalized_type.startswith("antenna") or antenna_4g or antenna_5g or has_antenna:
        canonical["antenna_4g"] = _normalize(antenna_4g)
        canonical["antenna_5g"] = _normalize(antenna_5g)
        canonical["structure"]["structure_case"] = normalize_structure_case(
            structure.get("structure_case") or data.get("structure_case")
        )

    # 1. Base Antenna mast height in structure
    if has_antenna and "hauteur_mat_m" in structure and structure["hauteur_mat_m"] is not None:
        try:
            canonical["structure"]["hauteur_mat_m"] = round(float(structure["hauteur_mat_m"]), 3)
        except (ValueError, TypeError):
            pass

    # 2. Per-equipment mast heights & plot settings for every enabled equipment (RRH, RRU, FH, and future <kind>_equipment)
    active_equipments = []
    equipment_keys = list(dict.fromkeys(
        ["rrh_equipment", "rru_equipment", "fh_equipment"]
        + [k for k in sorted(data.keys()) if str(k).endswith("_equipment") and str(k) not in ("td_equipment", "tgbt_equipment", "lovage_equipment")]
    ))
    for eq_key in equipment_keys:
        eq_blk = data.get(eq_key)
        if isinstance(eq_blk, dict) and eq_blk.get("enabled"):
            eq_copy = dict(eq_blk)
            kind = eq_key.replace("_equipment", "")
            active_equipments.append(kind)
            raw_h = eq_copy.get("hauteur_mat_m")
            if raw_h is None:
                sub_struct = data.get(f"structure_{kind}") or {}
                raw_h = sub_struct.get("hauteur_mat_m")
            if raw_h is None and not has_antenna:
                raw_h = structure.get("hauteur_mat_m")
            if raw_h is not None:
                try:
                    eq_copy["hauteur_mat_m"] = round(float(raw_h), 3)
                except (ValueError, TypeError):
                    pass
            is_kind_sp = resolve_sans_plot(data, calc_type=normalized_type, kind=kind)
            eq_copy["sans_plot"] = is_kind_sp
            eq_copy["with_plot"] = not is_kind_sp
            if kind in ("fh", "rrh", "rru"):
                default_h = 1.70 if kind == "fh" else 1.50
                try:
                    eq_h_val = float(eq_copy.get("hauteur_mat_m")) if eq_copy.get("hauteur_mat_m") is not None else default_h
                except (ValueError, TypeError):
                    eq_h_val = default_h
                eq_copy["echelle"] = resolve_support_echelle_label(eq_h_val, default_h, kind=kind)
            canonical[eq_key] = _normalize(eq_copy)
            sub_struct_key = f"structure_{kind}"
            if sub_struct_key in data and isinstance(data[sub_struct_key], dict):
                canonical[sub_struct_key] = _normalize(data[sub_struct_key])

    if "structure_fh" in data and isinstance(data["structure_fh"], dict):
        canonical["structure_fh"] = _normalize(data["structure_fh"])

    lovage_blk = data.get("boitier_lovage") or data.get("lovage_equipment")
    if isinstance(lovage_blk, dict) and lovage_blk.get("enabled"):
        lv_copy = dict(lovage_blk)
        active_equipments.append("lovage")
        raw_h = lv_copy.get("hauteur_mat_m")
        if raw_h is None:
            raw_h = (data.get("structure_lovage") or {}).get("hauteur_mat_m")
        if raw_h is None and not has_antenna:
            raw_h = structure.get("hauteur_mat_m")
        try:
            lv_copy["hauteur_mat_m"] = round(float(raw_h), 3) if raw_h is not None else 1.5
        except (ValueError, TypeError):
            lv_copy["hauteur_mat_m"] = 1.5
        is_lv_sp = resolve_sans_plot(data, calc_type=normalized_type, kind="lovage")
        lv_copy["sans_plot"] = is_lv_sp
        lv_copy["with_plot"] = not is_lv_sp
        lv_copy["echelle"] = resolve_support_echelle_label(lv_copy["hauteur_mat_m"], 1.50, kind="lovage")
        lv_copy.setdefault("cf_front", 1.47)
        lv_copy.setdefault("cf_lat", 1.19)
        for k in ("has_gps", "has_mdea", "gps", "mdea"):
            lv_copy.pop(k, None)
        comounts = resolve_lovage_comounts(data)
        if comounts["has_gps"] and comounts["gps"]:
            g = comounts["gps"]
            lv_copy["has_gps"] = True
            lv_copy["gps"] = {
                "enabled": True,
                "marque": g.get("marque"),
                "reference": g.get("reference"),
                "dimensions": g.get("dimensions"),
                "weight_kg": g.get("weight_kg", 0.0),
            }
        if comounts["has_mdea"] and comounts["mdea"]:
            m = comounts["mdea"]
            lv_copy["has_mdea"] = True
            lv_copy["mdea"] = {
                "enabled": True,
                "quantity": m.get("quantity", 1),
                "h_mm": m.get("h_mm"),
                "w_mm": m.get("w_mm"),
                "d_mm": m.get("d_mm"),
                "weight_kg": m.get("weight_kg"),
                "cf_front": m.get("cf_front"),
                "cf_lat": m.get("cf_lat"),
            }
        canonical["boitier_lovage"] = _normalize(lv_copy)
        if "structure_lovage" in data and isinstance(data["structure_lovage"], dict):
            canonical["structure_lovage"] = _normalize(data["structure_lovage"])

    op_for_td = normalize_operator(data.get("operateur") or data.get("operator"), fallback_site=data.get("site"))
    td_blk = data.get("td_equipment")
    if op_for_td not in OPERATORS_WITHOUT_TD and isinstance(td_blk, dict) and td_blk.get("enabled"):
        td_copy = dict(td_blk)
        active_equipments.append("td")
        raw_h = td_copy.get("hauteur_mat_m")
        if raw_h is None:
            raw_h = (data.get("structure_td") or {}).get("hauteur_mat_m")
        if raw_h is None and not has_antenna:
            raw_h = structure.get("hauteur_mat_m")
        try:
            td_copy["hauteur_mat_m"] = round(float(raw_h), 3) if raw_h is not None else 2.0
        except (ValueError, TypeError):
            td_copy["hauteur_mat_m"] = 2.0
        is_td_sp = resolve_sans_plot(data, calc_type=normalized_type, kind="td")
        td_copy["sans_plot"] = is_td_sp
        td_copy["with_plot"] = not is_td_sp
        td_copy["echelle"] = resolve_support_echelle_label(td_copy["hauteur_mat_m"], 2.0, kind="td")
        td_copy.setdefault("cf_front", 1.0)
        td_copy.setdefault("cf_lat", 1.0)
        canonical["td_equipment"] = _normalize(td_copy)
        if "structure_td" in data and isinstance(data["structure_td"], dict):
            canonical["structure_td"] = _normalize(data["structure_td"])

    if len(active_equipments) == 1:
        single_kind = active_equipments[0]
        if resolve_sans_plot(data, calc_type=normalized_type, kind=single_kind):
            canonical["sans_plot"] = True
    elif not active_equipments:
        is_rru = normalized_type in ("rru", "rru_sans_plot", "antenna_with_rru", "antenna_with_rru_sans_plot") or data.get("is_rru") is True
        is_fh = normalized_type in ("fh", "fh_sans_plot", "antenna_with_fh", "antenna_with_fh_sans_plot") or data.get("is_fh") is True
        is_lovage = normalized_type in ("lovage", "lovage_sans_plot", "antenna_with_lovage", "antenna_with_lovage_sans_plot") or data.get("is_lovage") is True
        is_td = normalized_type in ("td", "td_sans_plot", "antenna_with_td", "antenna_with_td_sans_plot") or data.get("is_td") is True
        target_kind = "td" if is_td else ("lovage" if is_lovage else ("fh" if is_fh else ("rru" if is_rru else normalized_type)))
        if resolve_sans_plot(data, calc_type=normalized_type, kind=target_kind):
            canonical["sans_plot"] = True

    op = normalize_operator(data.get("operateur") or data.get("operator"), fallback_site=data.get("site"))
    if op:
        canonical["operateur"] = op

    if "deflection_limit" in data:
        canonical["deflection_limit"] = _normalize(data["deflection_limit"])

    canonical_json = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    sha = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
    raw_hash = f"ndc_{normalized_type}_{sha[:24]}"
    if len(raw_hash) > 150:
        return f"ndc_v1_{sha[:32]}"
    return raw_hash


def _build_normalized_env(data: Dict[str, Any], include_plot_height: bool = False) -> Dict[str, Any]:
    environment = data.get("environment") or {}
    env_keys = ["region", "terrain_type", "building_height_m", "hauteur_batiment", "vb0", "qp_dan"]
    if include_plot_height:
        env_keys.append("plot_height_m")
    top_env = {k: data[k] for k in env_keys if k in data and k not in environment}
    env_src = (
        {
            k: v
            for k, v in environment.items()
            if include_plot_height or str(k).strip().lower() != "plot_height_m"
        }
        if isinstance(environment, dict)
        else {}
    )
    return _normalize({**top_env, **env_src})


def compute_stage_hashes(input_data: Dict[str, Any], calc_type: str = None) -> Dict[str, str]:
    """
    Compute isolated, fixed-length content-addressed hashes for each active structural stage
    (`antenna`, `rrh`, `rru`, `fh`, `lovage`).
    Changing one stage's physical parameters never invalidates the cache of independent stages.
    """
    data = input_data or {}
    normalized_type = str(calc_type or detect_calculation_type(data)).lower().strip()
    op = normalize_operator(data.get("operateur") or data.get("operator"), fallback_site=data.get("site"))
    structure = data.get("structure") or {}

    has_antenna = _has_active_antenna(data)
    rrh_eq = data.get("rrh_equipment")
    rru_eq = data.get("rru_equipment")
    fh_eq = data.get("fh_equipment")
    lovage_eq = data.get("boitier_lovage") or data.get("lovage_equipment")
    td_eq = data.get("td_equipment")

    rrh_active = (
        (isinstance(rrh_eq, dict) and bool(rrh_eq.get("enabled")))
        or data.get("is_rrh") is True
        or ("rrh" in normalized_type.split("_") and not (isinstance(rru_eq, dict) and rru_eq.get("enabled")))
    )
    rru_active = (not rrh_active) and (
        (isinstance(rru_eq, dict) and bool(rru_eq.get("enabled")))
        or data.get("is_rru") is True
        or "rru" in normalized_type.split("_")
    )
    fh_active = (
        (isinstance(fh_eq, dict) and bool(fh_eq.get("enabled")))
        or data.get("is_fh") is True
        or "fh" in normalized_type.split("_")
    )
    lovage_active = (
        (isinstance(lovage_eq, dict) and bool(lovage_eq.get("enabled")))
        or data.get("is_lovage") is True
        or "lovage" in normalized_type.split("_")
    )
    td_active = (
        op not in OPERATORS_WITHOUT_TD
        and (
            (isinstance(td_eq, dict) and bool(td_eq.get("enabled")))
            or data.get("is_td") is True
            or "td" in normalized_type.split("_")
        )
    )
    antenna_active = has_antenna or normalized_type == "antenna" or normalized_type.startswith("antenna_with_")

    def _hash_stage(stage: str, payload: Dict[str, Any]) -> str:
        body = {"version": STAGE_HASH_VERSION, "stage": stage, **payload}
        canonical_json = json.dumps(body, sort_keys=True, separators=(",", ":"))
        sha = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
        return f"stg_{stage}_{STAGE_HASH_VERSION}_{sha[:32]}"

    stage_hashes: Dict[str, str] = {}

    if antenna_active:
        struct_norm = _normalize(structure) if isinstance(structure, dict) else {}
        struct_norm["structure_case"] = normalize_structure_case(
            structure.get("structure_case") or data.get("structure_case")
        )
        if isinstance(structure, dict) and structure.get("hauteur_mat_m") is not None:
            try:
                struct_norm["hauteur_mat_m"] = round(float(structure["hauteur_mat_m"]), 3)
            except (ValueError, TypeError):
                pass
        ant_payload: Dict[str, Any] = {
            "environment": _build_normalized_env(data, include_plot_height=True),
            "structure": struct_norm,
            "antenna_4g": _normalize(data.get("antenna_4g") or {}),
            "antenna_5g": _normalize(data.get("antenna_5g") or {}),
        }
        if op:
            ant_payload["operateur"] = op
        if "deflection_limit" in data:
            ant_payload["deflection_limit"] = _normalize(data["deflection_limit"])
        stage_hashes["antenna"] = _hash_stage("antenna", ant_payload)

    for stage, eq_blk in (("rrh", rrh_eq), ("rru", rru_eq), ("fh", fh_eq)):
        is_active = (
            (stage == "rrh" and rrh_active)
            or (stage == "rru" and rru_active)
            or (stage == "fh" and fh_active)
        )
        if not is_active:
            continue
        eq_copy = dict(eq_blk) if isinstance(eq_blk, dict) else {}
        sub_struct = data.get(f"structure_{stage}") or {}
        raw_h = eq_copy.get("hauteur_mat_m")
        if raw_h is None and isinstance(sub_struct, dict):
            raw_h = sub_struct.get("hauteur_mat_m")
        if raw_h is None and not has_antenna and isinstance(structure, dict):
            raw_h = structure.get("hauteur_mat_m")
        default_h = 1.70 if stage == "fh" else 1.50
        try:
            h_val = round(float(raw_h), 3) if raw_h is not None else default_h
        except (ValueError, TypeError):
            h_val = default_h
        eq_copy["hauteur_mat_m"] = h_val
        is_sp = resolve_sans_plot(data, calc_type=normalized_type, kind=stage)
        eq_copy["sans_plot"] = is_sp
        eq_copy["with_plot"] = not is_sp
        eq_copy["echelle"] = resolve_support_echelle_label(h_val, default_h, kind=stage)

        st_payload: Dict[str, Any] = {
            "environment": _build_normalized_env(data, include_plot_height=False),
            f"{stage}_equipment": _normalize(eq_copy),
        }
        if isinstance(sub_struct, dict) and sub_struct:
            st_payload[f"structure_{stage}"] = _normalize(sub_struct)
        if stage in ("rrh", "rru") and op:
            st_payload["operateur"] = op
        if not has_antenna and isinstance(data.get("equipment"), dict) and data["equipment"]:
            st_payload["equipment"] = _normalize(data["equipment"])
        stage_hashes[stage] = _hash_stage(stage, st_payload)

    if lovage_active:
        lv_copy = dict(lovage_eq) if isinstance(lovage_eq, dict) else {}
        sub_struct = data.get("structure_lovage") or {}
        raw_h = lv_copy.get("hauteur_mat_m")
        if raw_h is None and isinstance(sub_struct, dict):
            raw_h = sub_struct.get("hauteur_mat_m")
        if raw_h is None and not has_antenna and isinstance(structure, dict):
            raw_h = structure.get("hauteur_mat_m")
        try:
            lv_copy["hauteur_mat_m"] = round(float(raw_h), 3) if raw_h is not None else 1.5
        except (ValueError, TypeError):
            lv_copy["hauteur_mat_m"] = 1.5
        is_lv_sp = resolve_sans_plot(data, calc_type=normalized_type, kind="lovage")
        lv_copy["sans_plot"] = is_lv_sp
        lv_copy["with_plot"] = not is_lv_sp
        lv_copy["echelle"] = resolve_support_echelle_label(lv_copy["hauteur_mat_m"], 1.50, kind="lovage")
        lv_copy.setdefault("cf_front", 1.47)
        lv_copy.setdefault("cf_lat", 1.19)
        for k in ("has_gps", "has_mdea", "gps", "mdea"):
            lv_copy.pop(k, None)
        comounts = resolve_lovage_comounts(data)
        if comounts["has_gps"] and comounts["gps"]:
            g = comounts["gps"]
            lv_copy["has_gps"] = True
            lv_copy["gps"] = {
                "enabled": True,
                "marque": g.get("marque"),
                "reference": g.get("reference"),
                "dimensions": g.get("dimensions"),
                "weight_kg": g.get("weight_kg", 0.0),
            }
        if comounts["has_mdea"] and comounts["mdea"]:
            m = comounts["mdea"]
            lv_copy["has_mdea"] = True
            lv_copy["mdea"] = {
                "enabled": True,
                "quantity": m.get("quantity", 1),
                "h_mm": m.get("h_mm"),
                "w_mm": m.get("w_mm"),
                "d_mm": m.get("d_mm"),
                "weight_kg": m.get("weight_kg"),
                "cf_front": m.get("cf_front"),
                "cf_lat": m.get("cf_lat"),
            }
        lv_payload: Dict[str, Any] = {
            "environment": _build_normalized_env(data, include_plot_height=False),
            "boitier_lovage": _normalize(lv_copy),
        }
        if isinstance(sub_struct, dict) and sub_struct:
            lv_payload["structure_lovage"] = _normalize(sub_struct)
        stage_hashes["lovage"] = _hash_stage("lovage", lv_payload)

    if td_active:
        td_copy = dict(td_eq) if isinstance(td_eq, dict) else {}
        sub_struct = data.get("structure_td") or {}
        raw_h = td_copy.get("hauteur_mat_m")
        if raw_h is None and isinstance(sub_struct, dict):
            raw_h = sub_struct.get("hauteur_mat_m")
        if raw_h is None and not has_antenna and isinstance(structure, dict):
            raw_h = structure.get("hauteur_mat_m")
        try:
            td_copy["hauteur_mat_m"] = round(float(raw_h), 3) if raw_h is not None else 2.0
        except (ValueError, TypeError):
            td_copy["hauteur_mat_m"] = 2.0
        is_td_sp = resolve_sans_plot(data, calc_type=normalized_type, kind="td")
        td_copy["sans_plot"] = is_td_sp
        td_copy["with_plot"] = not is_td_sp
        td_copy["echelle"] = resolve_support_echelle_label(td_copy["hauteur_mat_m"], 2.0, kind="td")
        td_copy.setdefault("cf_front", 1.0)
        td_copy.setdefault("cf_lat", 1.0)
        td_payload: Dict[str, Any] = {
            "environment": _build_normalized_env(data, include_plot_height=False),
            "td_equipment": _normalize(td_copy),
        }
        if isinstance(sub_struct, dict) and sub_struct:
            td_payload["structure_td"] = _normalize(sub_struct)
        if op:
            td_payload["operateur"] = op
        stage_hashes["td"] = _hash_stage("td", td_payload)

    return stage_hashes

