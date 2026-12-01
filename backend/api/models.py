import uuid
from django.db import models
from django.contrib.auth.models import User
from django.utils.translation import gettext_lazy as _


class Role(models.Model):
    """Role model for RBAC system"""
    name = models.CharField(max_length=50, unique=True, verbose_name=_("Role Name"))
    description = models.TextField(blank=True, verbose_name=_("Description"))
    permissions = models.JSONField(default=dict, blank=True, verbose_name=_("Permissions"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created At"))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Updated At"))

    class Meta:
        verbose_name = _("Role")
        verbose_name_plural = _("Roles")
        ordering = ['name']

    def __str__(self):
        return self.name


class EngineerProfile(models.Model):
    """Engineer-specific profile for RBAC"""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='engineer_profile', verbose_name=_("User"))
    employee_id = models.CharField(max_length=50, unique=True, verbose_name=_("Employee ID"))
    specializations = models.JSONField(default=list, blank=True, verbose_name=_("Specializations"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created At"))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Updated At"))

    class Meta:
        verbose_name = _("Engineer Profile")
        verbose_name_plural = _("Engineer Profiles")

    def __str__(self):
        return f"{self.user.username} - {self.employee_id}"


class UserProfile(models.Model):
    """Extended user profile"""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile', verbose_name=_("User"))
    phone = models.CharField(max_length=20, blank=True, verbose_name=_("Phone Number"))
    department = models.CharField(max_length=255, blank=True, verbose_name=_("Department"))
    role = models.ForeignKey(Role, on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_("Role"))
    avatar = models.ImageField(upload_to='avatars/', blank=True, null=True, verbose_name=_("Avatar"))
    client_logo = models.ImageField(upload_to='client_logos/', blank=True, null=True, verbose_name=_("Client Logo"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created At"))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Updated At"))

    class Meta:
        verbose_name = _("User Profile")
        verbose_name_plural = _("User Profiles")

    def __str__(self):
        return f"{self.user.username}'s Profile"


class ClientSubscription(models.Model):
    """Client subscription for tracking calculation quotas"""
    TIER_CHOICES = [
        ('BASIC', 'Basic'),
        ('PRO', 'Pro'),
        ('ENTERPRISE', 'Enterprise'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='subscription', verbose_name=_("User"))
    tier = models.CharField(max_length=20, choices=TIER_CHOICES, default='BASIC', verbose_name=_("Tier"))
    monthly_quota = models.IntegerField(default=50, verbose_name=_("Monthly Quota"))
    used_quota = models.IntegerField(default=0, verbose_name=_("Used Quota"))
    billing_cycle_reset = models.DateField(null=True, blank=True, verbose_name=_("Billing Cycle Reset"))

    class Meta:
        verbose_name = _("Client Subscription")
        verbose_name_plural = _("Client Subscriptions")

    def __str__(self):
        return f"{self.user.username} - {self.tier} ({self.used_quota}/{self.monthly_quota})"



class CalculationJob(models.Model):
    """
    Stores calculation jobs sent to the Unified Robot Worker.
    Acts as a catalog to cache results if the same input is requested again.
    """
    CALC_TYPES = [
        ("antenna", "Antenne (Base)"),
        ("rrh", "RRH"),
        ("rrh_sans_plot", "RRH Sans Plot"),
        ("rru", "RRU"),
        ("rru_sans_plot", "RRU Sans Plot"),
        ("fh", "FH"),
        ("fh_sans_plot", "FH Sans Plot"),
        ("antenna_with_rrh", "Antenne + RRH"),
        ("antenna_with_rrh_sans_plot", "Antenne + RRH Sans Plot"),
        ("antenna_with_rru", "Antenne + RRU"),
        ("antenna_with_rru_sans_plot", "Antenne + RRU Sans Plot"),
        ("antenna_with_fh", "Antenne + FH"),
        ("antenna_with_fh_sans_plot", "Antenne + FH Sans Plot"),
        ("lovage", "Boîtier de Lovage"),
        ("lovage_sans_plot", "Boîtier de Lovage Sans Plot"),
        ("antenna_with_lovage", "Antenne + Boîtier de Lovage"),
        ("antenna_with_lovage_sans_plot", "Antenne + Boîtier de Lovage Sans Plot"),
        ("td", "TD"),
        ("td_sans_plot", "TD Sans Plot"),
        ("antenna_with_td", "Antenne + TD"),
        ("antenna_with_td_sans_plot", "Antenne + TD Sans Plot"),
        ("parabole", "Parabole"),
        ("coffret", "Coffret"),
    ]

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('PROCESSING', 'Processing'),
        ('RUNNING', 'Running'),
        ('COMPLETED', 'Completed'),
        ('FAILED', 'Failed'),
        ('REJECTED', 'Rejected'),
    ]

    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='calculation_jobs', verbose_name=_("User"))
    client_id = models.CharField(max_length=128, default="default_client", blank=True, verbose_name=_("Client ID"))
    calculation_type = models.CharField(max_length=128, blank=True, default="antenna", verbose_name=_("Calculation Type"))

    # Deterministic physical hash for instant deduplication & caching
    ndc_hash = models.CharField(max_length=160, db_index=True, null=True, blank=True, verbose_name=_("NDC Hash"))
    input_hash = models.CharField(max_length=160, db_index=True, blank=True, null=True, verbose_name=_("Legacy Input Hash"))
    stage_hashes = models.JSONField(default=dict, blank=True, verbose_name=_("Per-Stage Hashes"))
    is_cached = models.BooleanField(default=False, verbose_name=_("Is Cached"))

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING', verbose_name=_("Status"))
    input_data = models.JSONField(default=dict, verbose_name=_("Input Data"))
    result_data = models.JSONField(null=True, blank=True, verbose_name=_("Result Data"))
    error_message = models.TextField(blank=True, null=True, verbose_name=_("Error Message"))
    credits_consumed = models.IntegerField(default=1, verbose_name=_("Credits Consumed"))

    # Base Antenna Files
    screenshot = models.ImageField(upload_to='screenshots/', null=True, blank=True, verbose_name=_("Screenshot"))
    verification_screenshot = models.ImageField(upload_to='screenshots/verification/', null=True, blank=True, verbose_name=_("Verification Screenshot"))
    note_de_calcul = models.FileField(upload_to='notes_de_calcul/', null=True, blank=True, verbose_name=_("Note de Calcul"))
    note_mat = models.FileField(upload_to='notes_de_calcul/', null=True, blank=True, verbose_name=_("Note Mât (RTF)"))
    note_plot = models.FileField(upload_to='notes_de_calcul/', null=True, blank=True, verbose_name=_("Note Plot (RTF)"))
    assemblage_note = models.FileField(upload_to='assemblages/', null=True, blank=True, verbose_name=_("Assemblage Note"))
    reactions_file = models.FileField(upload_to='reactions/', null=True, blank=True, verbose_name=_("Reactions File"))

    # Dedicated RRH Support Files (Preserves Antenna files in composite Antenna+RRH jobs)
    note_de_calcul_rrh = models.FileField(upload_to='notes_rrh/', null=True, blank=True, verbose_name=_("Note de Calcul RRH (RTF)"))
    rrh_assemblage_note = models.FileField(upload_to='notes_rrh/', null=True, blank=True, verbose_name=_("Note Assemblage RRH (RTF)"))
    rrh_verification_screenshot = models.ImageField(upload_to='verif_rrh/', null=True, blank=True, verbose_name=_("Capture Vérification RRH"))
    rrh_tableau_charges = models.ImageField(upload_to='charges_rrh/', null=True, blank=True, verbose_name=_("Tableau Charges RRH"))
    rrh_reactions_file = models.FileField(upload_to='reactions_rrh/', null=True, blank=True, verbose_name=_("Fichier Réactions RRH"))
    rrh_screenshot = models.ImageField(upload_to='screenshots_rrh/', null=True, blank=True, verbose_name=_("Capture 3D RRH"))

    # Dedicated FH Support Files (Preserves Antenna files in composite Antenna+FH jobs)
    note_de_calcul_fh = models.FileField(upload_to='notes_fh/', null=True, blank=True, verbose_name=_("Note de Calcul FH (RTF)"))
    fh_note_mat = models.FileField(upload_to='notes_fh/', null=True, blank=True, verbose_name=_("Note Mât FH (RTF)"))
    fh_note_plot = models.FileField(upload_to='notes_fh/', null=True, blank=True, verbose_name=_("Note Plot FH (RTF)"))
    fh_assemblage_note = models.FileField(upload_to='notes_fh/', null=True, blank=True, verbose_name=_("Note Assemblage FH (RTF)"))
    fh_verification_screenshot = models.ImageField(upload_to='verif_fh/', null=True, blank=True, verbose_name=_("Capture Vérification FH"))
    fh_tableau_charges = models.ImageField(upload_to='charges_fh/', null=True, blank=True, verbose_name=_("Tableau Charges FH"))
    fh_reactions_file = models.FileField(upload_to='reactions_fh/', null=True, blank=True, verbose_name=_("Fichier Réactions FH"))
    fh_screenshot = models.ImageField(upload_to='screenshots_fh/', null=True, blank=True, verbose_name=_("Capture 3D FH"))

    # Compiled final document (generated by backend assembler)
    compiled_docx = models.FileField(upload_to='ndc/', null=True, blank=True, verbose_name=_("Compiled DOCX"))
    compiled_pdf = models.FileField(upload_to='ndc/', null=True, blank=True, verbose_name=_("Compiled PDF"))

    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created At"))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Updated At"))

    class Meta:
        verbose_name = _("Calculation Job")
        verbose_name_plural = _("Calculation Jobs")
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['ndc_hash', 'status', '-created_at'], name='calcjob_hash_status_created'),
            models.Index(fields=['user', '-created_at'], name='calcjob_user_created'),
        ]

    def __str__(self):
        return f"Job {self.id} [{self.calculation_type}] - {self.status}"


class CalculationStageCache(models.Model):
    """
    Content-addressed cache storing individual FEA stages (`antenna`, `rrh`, `rru`,
    `fh`, `lovage`) so composite jobs can reuse cached stages independently.
    """
    stage = models.CharField(max_length=24, db_index=True, verbose_name=_("Stage"))
    stage_hash = models.CharField(max_length=64, unique=True, db_index=True, verbose_name=_("Stage Hash"))
    source_job = models.ForeignKey(
        CalculationJob,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cached_stages',
        verbose_name=_("Source Job"),
    )
    result_payload = models.JSONField(default=dict, verbose_name=_("Stage Result Payload"))
    artifact_paths = models.JSONField(default=dict, verbose_name=_("Stage Artifact Paths"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created At"))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Updated At"))

    class Meta:
        verbose_name = _("Calculation Stage Cache")
        verbose_name_plural = _("Calculation Stage Caches")
        indexes = [
            models.Index(fields=['stage', 'stage_hash'], name='stagecache_stage_hash'),
        ]

    def __str__(self):
        return f"{self.stage} [{self.stage_hash}]"


class GeneratedSiteNdc(models.Model):
    """
    Stores merged Site Note de Calcul documents generated for a user.
    Enables users to view and re-download past calculation reports in their account profile.
    """
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='site_ndcs', verbose_name=_("User"))
    site_name = models.CharField(max_length=255, blank=True, verbose_name=_("Nom du Site"))
    code_site = models.CharField(max_length=100, blank=True, verbose_name=_("Code Site"))
    client_name = models.CharField(max_length=255, blank=True, verbose_name=_("Client"))
    address = models.CharField(max_length=500, blank=True, verbose_name=_("Adresse"))
    operator = models.CharField(max_length=50, blank=True, verbose_name=_("Opérateur"))
    pdf_url = models.CharField(max_length=500, verbose_name=_("URL du PDF"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Date de Génération"))

    class Meta:
        verbose_name = _("Note de Calcul Générée")
        verbose_name_plural = _("Notes de Calcul Générées")
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', '-created_at'], name='sitendc_user_created'),
        ]

    def __str__(self):
        return f"NDC - {self.code_site or self.site_name or 'Site'} ({self.created_at.strftime('%Y-%m-%d %H:%M')})"


class PdfGenerationTask(models.Model):
    """Tracks asynchronous Note de Calcul PDF assembly jobs running in Django-Q2."""

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('RUNNING', 'Running'),
        ('COMPLETED', 'Completed'),
        ('FAILED', 'Failed'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pdf_generation_tasks',
        verbose_name=_("User"),
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING', verbose_name=_("Status"))
    pdf_url = models.CharField(max_length=512, blank=True, default='', verbose_name=_("PDF URL"))
    error_message = models.TextField(blank=True, default='', verbose_name=_("Error Message"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Created At"))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Updated At"))

    class Meta:
        verbose_name = _("PDF Generation Task")
        verbose_name_plural = _("PDF Generation Tasks")
        ordering = ['-created_at']

    def __str__(self):
        return f"PdfTask {self.id} [{self.status}]"

