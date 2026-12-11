# from django.db import models
from django.core.validators import FileExtensionValidator
from django.db import models
from django import forms
from django.core.management.base import BaseCommand
from multiselectfield import MultiSelectField
from django.utils.text import slugify
from django.db.models import Max
from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin
)
from companies.models import Company

class Marital_Status(models.TextChoices):
    SINGLE = 'SINGLE'
    MARRIED = 'MARRIED'


class User_Status(models.TextChoices):
    """
    User status — admin-settable availability state.

    Manual values (the admin sets these via PATCH):
      - ON_SITE          : free / available
      - VACATION         : on vacation
      - MEDICAL_VACATION : on medical leave

    Computed values (derived from contracts, see Users.get_effective_status):
      - ON_BOARD         : currently on a ship with an Active/Signed contract
      - NEW_APPLICANT    : no contract history at all (never been placed)

    Manual values always win over computed values — a user on
    VACATION who happens to have an Active contract is still shown
    as VACATION until the admin lifts that override.
    """
    ON_SITE = 'ON_SITE', 'ON_SITE'
    ON_BOARD = 'ON_BOARD', 'ON BOARD'
    VACATION = 'VACATION', 'VACATION'
    MEDICAL_VACATION = 'MEDICAL_VACATION', 'MEDICAL VACATION'
    NEW_APPLICANT = 'NEW_APPLICANT', 'NEW APPLICANT'


# Roles that belong to the internal team rather than to the seafarer pool.
# They do the approving, so they are never "applicants" and never sit in
# the NEW_APPLICANT (pending) state.
#
# This is the single source of truth for "is this a staff role" — the
# serializer (default staff password, approval on promotion) and the
# status resolver both read it.
STAFF_ROLES = ('Admin', 'HR Manager', 'Recruiter')


def staff_role_approval_status(current_status):
    """The status to store when an account is promoted to a staff role.

    A promotion IS the approval — the admin has vouched for the person,
    so they must not remain in the NEW_APPLICANT ("pending") state.
    VACATION and MEDICAL_VACATION are explicit admin overrides and are
    preserved as-is; everything else becomes ON_SITE ("approved /
    available").
    """
    current = (current_status or '').strip()
    if current in (User_Status.VACATION, User_Status.MEDICAL_VACATION):
        return current
    return User_Status.ON_SITE


class Nationality(models.TextChoices):
    """
    Curated list of nationalities commonly seen in the maritime
    workforce, used as a UI hint on Users.nationality.

    This is an OPT-IN constraint at the form/serializer layer only —
    the DB column is still VARCHAR(50), so:
      - existing rows with values NOT in this list stay valid
      - direct SQL inserts (or `Model.objects.create(nationality=...)`
        bypassing the serializer) can still set any string
      - the frontend dropdown can show this entire list to give
        users options that aren't yet in the DB

    The /api/nationalities/ endpoint returns ONLY the values that are
    actually in the DB, so adding choices here doesn't immediately
    populate the dropdown — values appear once a user is assigned
    them. The frontend can use GET /api/nationalities/ to render the
    current dropdown and fall back to this list (via OPTIONS on the
    user endpoint) if needed.

    Stored value (left side) is the canonical spelling; display label
    (right side) is the human-friendly form. For consistency with
    existing prod data we use the demonym ("Egyptian", "Filipino")
    rather than the country name ("Egypt", "Philippines") so the
    dropdown options match what's already in the DB.
    """
    # --- MENA / Africa ---
    EGYPTIAN = 'Egyptian', 'Egyptian'
    ALGERIAN = 'Algerian', 'Algerian'
    MOROCCAN = 'Moroccan', 'Moroccan'
    TUNISIAN = 'Tunisian', 'Tunisian'
    LIBYAN = 'Libyan', 'Libyan'
    SUDANESE = 'Sudanese', 'Sudanese'
    SOUTH_AFRICAN = 'South African', 'South African'
    NIGERIAN = 'Nigerian', 'Nigerian'
    GHANAIAN = 'Ghanaian', 'Ghanaian'
    KENYAN = 'Kenyan', 'Kenyan'
    ETHIOPIAN = 'Ethiopian', 'Ethiopian'

    # --- Asia ---
    INDIAN = 'Indian', 'Indian'
    PAKISTANI = 'Pakistani', 'Pakistani'
    BANGLADESHI = 'Bangladeshi', 'Bangladeshi'
    SRI_LANKAN = 'Sri Lankan', 'Sri Lankan'
    FILIPINO = 'Filipino', 'Filipino'
    INDONESIAN = 'Indonesian', 'Indonesian'
    MALAYSIAN = 'Malaysian', 'Malaysian'
    SINGAPOREAN = 'Singaporean', 'Singaporean'
    THAI = 'Thai', 'Thai'
    VIETNAMESE = 'Vietnamese', 'Vietnamese'
    BURMESE = 'Burmese', 'Burmese'
    CAMBODIAN = 'Cambodian', 'Cambodian'
    CHINESE = 'Chinese', 'Chinese'
    HONG_KONGER = 'Hong Konger', 'Hong Konger'
    TAIWANESE = 'Taiwanese', 'Taiwanese'
    JAPANESE = 'Japanese', 'Japanese'
    SOUTH_KOREAN = 'South Korean', 'South Korean'
    NORTH_KOREAN = 'North Korean', 'North Korean'
    MONGOLIAN = 'Mongolian', 'Mongolian'
    NEPALESE = 'Nepalese', 'Nepalese'

    # --- Middle East ---
    TURKISH = 'Turkish', 'Turkish'
    SAUDI = 'Saudi', 'Saudi'
    EMIRATI = 'Emirati', 'Emirati'
    QATARI = 'Qatari', 'Qatari'
    KUWAITI = 'Kuwaiti', 'Kuwaiti'
    BAHRAINI = 'Bahraini', 'Bahraini'
    OMANI = 'Omani', 'Omani'
    YEMENI = 'Yemeni', 'Yemeni'
    JORDANIAN = 'Jordanian', 'Jordanian'
    LEBANESE = 'Lebanese', 'Lebanese'
    SYRIAN = 'Syrian', 'Syrian'
    IRAQI = 'Iraqi', 'Iraqi'
    IRANIAN = 'Iranian', 'Iranian'
    ISRAELI = 'Israeli', 'Israeli'
    PALESTINIAN = 'Palestinian', 'Palestinian'

    # --- Europe ---
    BRITISH = 'British', 'British'
    IRISH = 'Irish', 'Irish'
    FRENCH = 'French', 'French'
    GERMAN = 'German', 'German'
    DUTCH = 'Dutch', 'Dutch'
    BELGIAN = 'Belgian', 'Belgian'
    SPANISH = 'Spanish', 'Spanish'
    PORTUGUESE = 'Portuguese', 'Portuguese'
    ITALIAN = 'Italian', 'Italian'
    GREEK = 'Greek', 'Greek'
    SWEDISH = 'Swedish', 'Swedish'
    NORWEGIAN = 'Norwegian', 'Norwegian'
    DANISH = 'Danish', 'Danish'
    FINNISH = 'Finnish', 'Finnish'
    ICELANDIC = 'Icelandic', 'Icelandic'
    SWISS = 'Swiss', 'Swiss'
    AUSTRIAN = 'Austrian', 'Austrian'
    POLISH = 'Polish', 'Polish'
    CZECH = 'Czech', 'Czech'
    SLOVAK = 'Slovak', 'Slovak'
    HUNGARIAN = 'Hungarian', 'Hungarian'
    ROMANIAN = 'Romanian', 'Romanian'
    BULGARIAN = 'Bulgarian', 'Bulgarian'
    SERBIAN = 'Serbian', 'Serbian'
    CROATIAN = 'Croatian', 'Croatian'
    BOSNIAN = 'Bosnian', 'Bosnian'
    MONTENEGRIN = 'Montenegrin', 'Montenegrin'
    ALBANIAN = 'Albanian', 'Albanian'
    MACEDONIAN = 'Macedonian', 'Macedonian'
    SLOVENIAN = 'Slovenian', 'Slovenian'
    GREEK_CYPRIOT = 'Greek Cypriot', 'Greek Cypriot'
    TURKISH_CYPRIOT = 'Turkish Cypriot', 'Turkish Cypriot'
    MALTESE = 'Maltese', 'Maltese'

    # --- Eastern Europe / Central Asia ---
    RUSSIAN = 'Russian', 'Russian'
    UKRAINIAN = 'Ukrainian', 'Ukrainian'
    BELARUSIAN = 'Belarusian', 'Belarusian'
    MOLDOVAN = 'Moldovan', 'Moldovan'
    GEORGIAN = 'Georgian', 'Georgian'
    ARMENIAN = 'Armenian', 'Armenian'
    AZERBAIJANI = 'Azerbaijani', 'Azerbaijani'
    KAZAKH = 'Kazakh', 'Kazakh'
    UZBEK = 'Uzbek', 'Uzbek'
    TURKMEN = 'Turkmen', 'Turkmen'
    KYRGYZ = 'Kyrgyz', 'Kyrgyz'
    TAJIK = 'Tajik', 'Tajik'

    # --- Baltic ---
    LITHUANIAN = 'Lithuanian', 'Lithuanian'
    LATVIAN = 'Latvian', 'Latvian'
    ESTONIAN = 'Estonian', 'Estonian'

    # --- Americas ---
    AMERICAN = 'American', 'American'
    CANADIAN = 'Canadian', 'Canadian'
    MEXICAN = 'Mexican', 'Mexican'
    BRAZILIAN = 'Brazilian', 'Brazilian'
    ARGENTINE = 'Argentine', 'Argentine'
    CHILEAN = 'Chilean', 'Chilean'
    COLOMBIAN = 'Colombian', 'Colombian'
    PERUVIAN = 'Peruvian', 'Peruvian'
    VENEZUELAN = 'Venezuelan', 'Venezuelan'
    ECUADORIAN = 'Ecuadorian', 'Ecuadorian'

    # --- Oceania ---
    AUSTRALIAN = 'Australian', 'Australian'
    NEW_ZEALANDER = 'New Zealander', 'New Zealander'
    FIJIAN = 'Fijian', 'Fijian'
    PAPUA_NEW_GUINEAN = 'Papua New Guinean', 'Papua New Guinean'

    # --- Catch-all ---
    OTHER = 'Other', 'Other'



RANKS = [
    ('DO-1.000', 'Master / Captain'),
    ('DO-2.000', 'Staff Captain'),
    ('DO-3.000', 'Chief Officer / Chief Mate'),
    ('DO-4.000', 'Second Officer'),
    ('DO-5.000', 'Third Officer'),
    ('DO-7.000', 'Dynamic Positioning Operator (DPO)'),
    ('DO-8.000', 'ROV Supervisor'),
    ('DO-9.000', 'Offshore Installation Manager'),
    ('DO-10.000', 'Deck Cadet'),
    ('DR-1.000', 'Bosun'),
    ('DR-2.000', 'ABLE SEAFARER DECK'),
    ('DR-3.000', 'Able Seaman (AB)'),
    ('DR-4.000', 'Ordinary Seaman (OS)'),
    ('DR-5.000', 'Carpenter'),
    ('DR-6.000', 'Pumpman'),
    ('DR-7.000', 'Crane Operator'),
    ('DR-8.000', 'Water and Pool'),
    ('DR-9.000', 'Security Guard'),
    ('DR-10.000', 'Life Guard'),
    ('DR-11.000', 'Upholsterer'),
    ('DR-12.000', 'Doctor'),
    ('DR-13.000', 'Hotel Director'),
    ('DR-14.000', 'Assistant Hotel Director'),
    ('DR-15.000', 'Purser'),
    ('DR-16.000', 'Assistant Purser'),
    ('DR-17.000', 'Food & Beverage Manager'),
    ('DR-18.000', 'Executive Chef'),
    ('DR-19.000', 'Chief Housekeeper'),
    ('DR-20.000', 'Guest Services Manager'),
    ('DR-21.000', 'Restaurant Manager'),
    ('DR-22.000', 'Head Waiter'),
    ('DR-23.000', 'Waiter'),
    ('DR-24.000', 'F&B attendant'),
    ('DR-25.000', 'Bartender'),
    ('DR-26.000', 'Cabin Steward'),
    ('DR-27.000', 'Laundryman'),
    ('DR-28.000', 'Cook'),
    ('DR-29.000', '2nd Cook'),
    ('DR-30.000', '3rd Cook'),
    ('DR-31.000', 'Assistant Cook'),
    ('DR-32.000', 'Baker'),
    ('DR-33.000', 'Assistant Baker'),
    ('DR-34.000', 'Pastry'),
    ('DR-35.000', 'Assistant pastry'),
    ('DR-36.000', 'Butcher'),
    ('DR-37.000', 'Steward'),
    ('DR-38.000', 'Utility Galley'),
    ('DR-39.000', 'Tour Expert'),
    ('DR-40.000', 'Photographer'),
    ('EO-1.000', 'Chief Engineer'),
    ('EO-2.000', 'Second Engineer'),
    ('EO-3.000', 'Third Engineer'),
    ('EO-4.000', 'Fourth Engineer'),
    ('EO-5.000', 'ETO'),
    ('EO-6.000', '2ND ETO'),
    ('EO-7.000', '3RD ETO'),
    ('EO-8.000', 'ELECTRICAL ENGINEER'),
    ('EO-9.000', 'Refrigeration Engineer'),
    ('EO-10.000', 'HVAC Engineer'),
    ('EO-11.000', 'Engine Cadet'),
    ('EO-12.000', 'Gas Engineer'),
    ('EO-13.000', 'Cargo Engineer'),
    ('EO-14.000', 'Reliquefaction Engineer'),
    ('ER-1.000', 'Able Seafarer Engine III/5'),
    ('ER-2.000', 'Motorman'),
    ('ER-3.000', 'Mechanic'),
    ('ER-4.000', 'Oiler'),
    ('ER-5.000', 'Wiper'),
    ('ER-6.000', 'Fitter'),
    ('ER-7.000', 'Welder'),
    ('ER-8.000', 'Plumber'),
    ('ER-9.000', 'Assistant Plumber'),
    ('ER-10.000', 'Water and Pool'),
    ('ER-11.000', 'Electrician'),
    ('ER-12.000', '2nd Electrician'),
    ('ER-13.000', '3rd Electrician'),
    ('ER-14.000', 'Assistant Electrician'),
    ('ER-15.000', 'Trainee Electrician'),
    ('ER-16.000', 'AC Technician'),
    ('ER-17.000', 'Senior Accommodation Repairman'),
    ('ER-18.000', 'junior Accommodation Repairman'),
]



CERTIFICATES = [
    ("PERSONAL_SURVIVAL_TECHNIQUES", "Personal Survival Techniques"),
    ("PROFICIENCY_IN_PERSONAL_SURVIVAL_TECHNIQUES", "Proficiency In Personal Survival Techniques"),
    ("FIRE_PREVENTION_AND_FIRE_FIGHTING", "Fire Prevention and Fire Fighting"),
    ("ADVANCED_FIRE_PREVENTION_AND_FIRE_FIGHTING", "Advanced Fire Prevention and Fire Fighting"),
    ("ELEMENTARY_FIRST_AID", "Elementary First Aid"),
    ("MEDICAL_CARE_STUDIES", "Medical Care Studies"),
    ("PERSONAL_SAFETY_AND_SOCIAL_RESPONSIBILITIES", "Personal Safety and Social Responsibilities"),
    ("PROFICIENCY_OF_SECURITY_AWARENESS_TRAINING_SEAFARERS", "Proficiency Of Security Awareness Training Seafarers"),
    ("PROFICIENCY_AS_SHIP_SECURITY_OFFICER_PSSO", "Proficiency as a Ship Security Officer (PSSO)"),
    ("PROFICIENCY_IN_SURVIVAL_CRAFT_AND_RESCUE_BOATS", "Proficiency In Survival Craft & Rescue Boats"),
    ("GMDSS", "G.M.D.S.S"),
    ("COMMUNICATIONS", "Communications"),
    ("ADVANCED_COMMUNICATIONS", "Advanced Communications"),
    ("ECDIS_ADVANCED_SIMULATOR_MANAGEMENT_LEVEL", "ECDIS Advanced Simulator (Management Level)"),
    ("ECDIS_SIMULATOR_OPERATION_LEVEL", "ECDIS Simulator (Operation Level)"),
    ("PREVENTION_AND_COMBATING_OF_MARINE_POLLUTION", "Prevention and Combating of Marine Pollution"),
    ("RADAR_AND_ARPA_SIMULATOR_AND_SEARCH_AND_RESCUE", "Radar & ARPA Simulator and Search & Rescue"),
    ("ARPA_SIMULATOR_AND_SEARCH", "ARPA Simulator and Search"),
    ("MARINE_RADAR_AND_AUTOMATIC_RADAR_PLOTTING", "Marine Radar and Automatic Radar Plotting"),
    ("BRIDGE_RESOURCE_MANAGEMENT_BRM", "Bridge Resource Management (B.R.M)"),
    ("ENGINE_RESOURCE_MANAGEMENT_ERM", "Engine Resource Management (E.R.M)"),
    ("NAVIGATIONAL_WATCH_KEEPING", "Navigational Watch Keeping"),
    ("PROFICIENCY_FOR_RATING_FORMING_PART_OF_NAVIGATIONAL_WATCH_II_4", "Proficiency for Rating forming part of Navigational watch (II/4)"),
    ("HIGH_VOLTAGE_TRAINING_OPERATION_OF_SHIP_1000V_AND_MORE", "High Voltage Training – Operation of Ship (1000 Volt and More)"),
    ("PASSENGER_SAFETY_CARGO_SAFETY_AND_HULL_INTEGRITY", "Passenger Safety Cargo Safety and Hull Integrity"),
    ("CROWD_MANAGEMENT_TRAINING", "Crowd Management Training"),
    ("CRISIS_MANAGEMENT_AND_HUMAN_BEHAVIOR_TRAINING", "Crisis Management and Human Behavior Training"),
    ("SAFETY_TRAINING_FOR_PERSONAL_PROVIDING_DIRECT_PASSENGER_SERVICES", "Safety training for Personal Prov. Direct Passengers"),
    ("PRACTICAL_ABILITY_TO_PREPARE_MEALS_MLC_2006", "Practical Ability to Prepare Meals (MLC 2006)"),
    ("PERSONAL_HYGIENE_AND_ENVIRONMENTAL_PROTECTION_MLC_2006", "Personal Hygiene and Envir. Protection (MLC 2006)"),
    ("SAFETY_AND_HEALTH_IN_PROVISION_OF_MEALS_MLC_2006", "Safety and Health in the Provision Meals (MLC 2006)"),
    ("FOOD_STORAGE_AND_INVENTORY_CONTROL_MLC_2006", "Food Storage and Inventory Control (MLC 2006)"),
    ("SHIPS_COOK_CERTIFICATE_MLC_2006", "Ships Cook Certificate (MLC 2006)"),
    ("ABLE_SEAFARER_DECK", "Able Seafarer Deck"),
    ("PROFICIENCY_FOR_ABLE_SEAFARER_DECK_II_5", "Proficiency for Able Seafarer Deck (II/5)"),
    ("ENGINEERING_WATCH_KEEPING", "Engineering Watch Keeping"),
    ("PROFICIENCY_FOR_RATING_FORMING_PART_OF_WATCH_IN_ENGINE_ROOM", "Proficiency for Rating forming part of a watch in engine room"),
    ("ABLE_SEAFARER_ENGINE", "Able Seafarer Engine"),
    ("PROFICIENCY_FOR_ABLE_SEAFARER_ENGINE_III_5", "Proficiency for Able Seafarer Engine (III/5)"),
    ("ELECTRO_TECHNICAL_RATING", "Electro Technical Rating"),
    ("PROFICIENCY_FOR_ELECTRO_TECHNICAL_RATING_III_7", "Proficiency for Electro Technical Rating (III/7)"),
    ("DP_INDUCTION_DP_ADVANCED", "D.p. induction/ d.p. advanced"),
    ("DP_OPERATOR_UNLIMITED", "D.p. operator (unlimited)"),
    ("OTHERS_CERTIFICATES", "Others"),
]

SIZE_CHOICES = [
    ("S", "S"),
    ("M", "M"),
    ("L", "L"),
    ("XL", "XL"),
    ("XXL", "XXL"),
    ("XXXL", "XXXL"),
]


class Rank(models.Model):
    code = models.CharField(max_length=780, unique=True)
    name = models.CharField(max_length=780)

    def __str__(self):
        return f"{self.code} - {self.name}"
    

class UserRank(models.Model):
    """A rank assignment: one person holds one position, with its own code.

    The assigned code is issued by the model itself: the position's prefix
    plus a running number, e.g. ``DR-2.001`` for the first ABLE SEAFARER
    DECK, ``DR-2.002`` for the next one, and so on.

    The number is counted **per rank** -- not per raw prefix.  The prefix
    of ``DR-2.000`` is ``DR-2``, and ``DR-2`` is also the start of
    ``DR-20.000`` ... ``DR-29.000``, so a ``startswith`` lookup mixed two
    different positions together, took the highest number of the wrong
    position and handed the same code out again and again (37 people
    ended up with ``DR-2.002``).
    """

    user = models.ForeignKey("Users", on_delete=models.CASCADE, related_name="user_ranks")
    rank = models.ForeignKey("Rank", on_delete=models.CASCADE)
    assigned_code = models.CharField(max_length=20, blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["rank", "assigned_code"],
                name="unique_assigned_code_per_rank",
            ),
        ]

    # ── the code ────────────────────────────────────────────────────────

    @staticmethod
    def code_prefix(rank):
        """The prefix of the codes issued for a rank: 'DO-1' for 'DO-1.000'."""
        code = str(getattr(rank, "code", "") or "RANK")
        return code.split(".")[0]

    @staticmethod
    def code_number(assigned_code):
        """The number part of an assigned code, or ``None`` if it has none."""
        try:
            return int(str(assigned_code).split(".")[-1])
        except (TypeError, ValueError):
            return None

    @classmethod
    def next_assigned_code(cls, rank):
        """The next free code for a rank.

        The number comes from the codes already issued **for this exact
        rank**, compared as numbers (not as strings), and the result is
        checked against the codes in use so it can never be a duplicate.
        """
        if rank is None or getattr(rank, "id", None) is None:
            return None

        prefix = cls.code_prefix(rank)
        highest = 0
        rows = (
            cls.objects
            .filter(rank_id=rank.id)
            .exclude(assigned_code__isnull=True)
            .exclude(assigned_code="")
        )
        for row in rows:
            number = cls.code_number(row.assigned_code)
            if number is not None:
                highest = max(highest, number)

        number = highest
        while True:
            number += 1
            candidate = f"{prefix}.{number:03d}"
            if not cls.objects.filter(rank_id=rank.id, assigned_code=candidate).exists():
                return candidate

    def save(self, *args, **kwargs):
        if not self.assigned_code:
            self.assigned_code = self.next_assigned_code(self.rank)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.assigned_code} - {self.rank.name}"


class Certificate(models.Model):
    code = models.CharField(max_length=100, unique=True)
    name = models.CharField(max_length=255)

    def __str__(self):
        return self.name


class CustomUserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("The Email field must be set")
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        return self.create_user(email, password, **extra_fields)

class LanguageProficiency(models.Model):
    # Language Options
    LANGUAGE_CHOICES = [
        ('English', 'English'),
        ('Spanish', 'Spanish'),
        ('French', 'French'),
        ('German', 'German'),
        ('Italian', 'Italian'),
        ('Portuguese', 'Portuguese'),
        ('Dutch', 'Dutch'),
        ('Russian', 'Russian'),
        ('Chinese (Mandarin)', 'Chinese (Mandarin)'),
        ('Japanese', 'Japanese'),
        ('Korean', 'Korean'),
        ('Arabic', 'Arabic'),
        ('Hindi', 'Hindi'),
        ('Greek', 'Greek'),
        ('Polish', 'Polish'),
        ('Turkish', 'Turkish'),
        ('Swedish', 'Swedish'),
        ('Norwegian', 'Norwegian'),
        ('Danish', 'Danish'),
        ('Finnish', 'Finnish'),
        ('Czech', 'Czech'),
        ('Romanian', 'Romanian'),
        ('Ukrainian', 'Ukrainian'),
        ('Thai', 'Thai'),
        ('Vietnamese', 'Vietnamese'),
        ('Indonesian', 'Indonesian'),
        ('Malay', 'Malay'),
        ('Tagalog', 'Tagalog'),
        ('Other', 'Other'),
    ]
    
    # CEFR Level Options
    CEFR_CHOICES = [
        ('A1', 'A1 - Beginner'),
        ('A2', 'A2 - Elementary'),
        ('B1', 'B1 - Intermediate'),
        ('B2', 'B2 - Upper Intermediate'),
        ('C1', 'C1 - Advanced'),
        ('C2', 'C2 - Proficient'),
    ]

    # Linking to your specific 'Users' model
    # related_name='languages' allows you to call user.languages.all()
    user = models.ForeignKey(
        'Users', 
        on_delete=models.CASCADE, 
        related_name='languages'
    )
    
    # Fields as requested
    language = models.CharField(max_length=100, choices=LANGUAGE_CHOICES)
    general_remarks = models.IntegerField(default=0)
    
    # Proficiency Levels
    PROFICIENCY_CHOICES = [
        ('Elementary', 'Elementary'),
        ('Intermediate', 'Intermediate'),
        ('Advanced', 'Advanced'),
        ('Native', 'Native'),
    ]
    speaking_level = models.CharField(max_length=50, choices=PROFICIENCY_CHOICES, blank=True, null=True)
    writing_level = models.CharField(max_length=50, choices=PROFICIENCY_CHOICES, blank=True, null=True)
    reading_level = models.CharField(max_length=50, choices=PROFICIENCY_CHOICES, blank=True, null=True)
    
    cefr_level = models.CharField(
        max_length=2, 
        choices=CEFR_CHOICES, 
        default='A1'
    )
    cefr_description = models.TextField(
        blank=True, 
        null=True, 
        help_text="Detailed description of the language ability based on CEFR"
    )

    attachment = models.FileField(upload_to='languages/', blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Language Proficiency"
        verbose_name_plural = "Language Proficiencies"

    def __str__(self):
        return f"{self.language} for {self.user.email}"
class Users(AbstractBaseUser, PermissionsMixin):
    # Authentication
    email = models.EmailField(max_length=100, unique=True)
    first_name = models.CharField(max_length=100)
    middle_name = models.CharField(max_length=100, blank=True)
    profile_image = models.ImageField(upload_to="users/", blank=True, null=True)

    # Personal Info
    age = models.IntegerField(null=True, blank=True)
    blood_type = models.CharField(max_length=5, blank=True)
    smoker = models.BooleanField(default=False)
    us_visa_status = models.CharField(max_length=50, blank=True)
    schengen_visa_status = models.CharField(max_length=50, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    marital_status = models.CharField(max_length=40, default="Single")
    register_code = models.CharField(
        max_length=50,
        unique=True,
        null=True,
        blank=True,
        help_text="Registration code from system or document"
    )

    # Position Information
    APPLICATION_POSITION_CHOICES = [
        ('Master / Captain', 'Master / Captain'),
        ('Staff Captain', 'Staff Captain'),
        ('Chief Officer / Chief Mate', 'Chief Officer / Chief Mate'),
        ('Second Officer', 'Second Officer'),
        ('Third Officer', 'Third Officer'),
        ('Dynamic Positioning Operator (DPO)', 'Dynamic Positioning Operator (DPO)'),
        ('ROV Supervisor', 'ROV Supervisor'),
        ('Offshore Installation Manager', 'Offshore Installation Manager'),
        ('Deck Cadet', 'Deck Cadet'),
        ('Bosun', 'Bosun'),
        ('ABLE SEAFARER DECK', 'ABLE SEAFARER DECK'),
        ('Able Seaman (AB)', 'Able Seaman (AB)'),
        ('Ordinary Seaman (OS)', 'Ordinary Seaman (OS)'),
        ('Carpenter', 'Carpenter'),
        ('Pumpman', 'Pumpman'),
        ('Crane Operator', 'Crane Operator'),
        ('Water and Pool', 'Water and Pool'),
        ('Security Guard', 'Security Guard'),
        ('Life Guard', 'Life Guard'),
        ('Upholsterer', 'Upholsterer'),
        ('Doctor', 'Doctor'),
        ('Hotel Director', 'Hotel Director'),
        ('Assistant Hotel Director', 'Assistant Hotel Director'),
        ('Purser', 'Purser'),
        ('Assistant Purser', 'Assistant Purser'),
        ('Food & Beverage Manager', 'Food & Beverage Manager'),
        ('Executive Chef', 'Executive Chef'),
        ('Chief Housekeeper', 'Chief Housekeeper'),
        ('Guest Services Manager', 'Guest Services Manager'),
        ('Restaurant Manager', 'Restaurant Manager'),
        ('Head Waiter', 'Head Waiter'),
        ('Waiter', 'Waiter'),
        ('F&B attendant', 'F&B attendant'),
        ('Bartender', 'Bartender'),
        ('Cabin Steward', 'Cabin Steward'),
        ('Laundryman', 'Laundryman'),
        ('Cook', 'Cook'),
        ('2nd Cook', '2nd Cook'),
        ('3rd Cook', '3rd Cook'),
        ('Assistant Cook', 'Assistant Cook'),
        ('Baker', 'Baker'),
        ('Assistant Baker', 'Assistant Baker'),
        ('Pastry', 'Pastry'),
        ('Assistant pastry', 'Assistant pastry'),
        ('Butcher', 'Butcher'),
        ('Steward', 'Steward'),
        ('Utility Galley', 'Utility Galley'),
        ('Tour Expert', 'Tour Expert'),
        ('Photographer', 'Photographer'),
        ('Chief Engineer', 'Chief Engineer'),
        ('Second Engineer', 'Second Engineer'),
        ('Third Engineer', 'Third Engineer'),
        ('Fourth Engineer', 'Fourth Engineer'),
        ('ETO', 'ETO'),
        ('2ND ETO', '2ND ETO'),
        ('3RD ETO', '3RD ETO'),
        ('ELECTRICAL ENGINEER', 'ELECTRICAL ENGINEER'),
        ('Refrigeration Engineer', 'Refrigeration Engineer'),
        ('HVAC Engineer', 'HVAC Engineer'),
        ('Engine Cadet', 'Engine Cadet'),
        ('Gas Engineer', 'Gas Engineer'),
        ('Cargo Engineer', 'Cargo Engineer'),
        ('Reliquefaction Engineer', 'Reliquefaction Engineer'),
        ('Able Seafarer Engine III/5', 'Able Seafarer Engine III/5'),
        ('Motorman', 'Motorman'),
        ('Mechanic', 'Mechanic'),
        ('Oiler', 'Oiler'),
        ('Wiper/Assistant Mechanic', 'Wiper/Assistant Mechanic'),
        ('Fitter', 'Fitter'),
        ('Welder', 'Welder'),
        ('Plumber', 'Plumber'),
        ('Assistant Plumber', 'Assistant Plumber'),
        ('Electrician', 'Electrician'),
        ('2nd Electrician', '2nd Electrician'),
        ('3rd Electrician', '3rd Electrician'),
        ('Assistant Electrician', 'Assistant Electrician'),
        ('Trainee Electrician', 'Trainee Electrician'),
        ('AC Technician', 'AC Technician'),
        ('Senior Accommodation Repairman', 'Senior Accommodation Repairman'),
        ('junior Accommodation Repairman', 'junior Accommodation Repairman'),
        ('Other', 'Other'),
    ]
    application_for_position = models.CharField(
        max_length=100, 
        blank=True, null=True, help_text="Application for position"
    )
    other_position = models.CharField(max_length=255, blank=True, null=True, help_text="Other position if not in the list")
    available_date = models.DateField(blank=True, null=True, help_text="Date of availability")

    register_date = models.DateField(
        null=True,
        blank=True,
        help_text="User registration date"
    )

    last_updated_date = models.DateTimeField(
        auto_now=True,
        help_text="Last time user data was updated"
    )
    user_status = models.CharField(max_length=40, choices=User_Status.choices, default=User_Status.ON_SITE)
    
    # Blacklist Status
    is_blacklisted = models.BooleanField(default=False)
    blacklist_reason = models.TextField(blank=True, null=True)

    nationality = models.CharField(
        max_length=50,
        choices=Nationality.choices,
        null=True,
        blank=True,
    )
    Place_Of_Birth = models.CharField(max_length=100, null=True, blank=True)
    Nearest_Port = models.CharField(max_length=200, null=True)
    Height_Cm = models.IntegerField(null=True, blank=True)
    Weight_Kg = models.IntegerField(null=True, blank=True)

    # Education
    college_or_school = models.CharField(max_length=200, null=True, blank=True)

    # Contact
    address = models.CharField(max_length=100, null=True)
    phone_number = models.CharField(max_length=20, blank=True)
    tel_number = models.CharField(max_length=20, blank=True, null=True)
    country = models.CharField(max_length=100, null=True, blank=True)
    city = models.CharField(max_length=100, null=True, blank=True)
    # Admin/Tracking
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Travel Documents
    passport_no = models.CharField(max_length=50, null=True, blank=True)
    passport_issue_date = models.DateField(null=True, blank=True)
    passport_expiry_date = models.DateField(null=True, blank=True)
    passport_issued_by = models.CharField(max_length=100, null=True, blank=True)
    passport_place_of_issue = models.CharField(max_length=100, null=True, blank=True)
    passport_attachment = models.FileField(upload_to='passports/', blank=True, null=True)

    seaman_book_no = models.CharField(max_length=50, null=True, blank=True)
    seaman_book_issue_date = models.DateField(null=True, blank=True)
    seaman_book_expiry_date = models.DateField(null=True, blank=True)
    seaman_book_issued_by = models.CharField(max_length=100, null=True, blank=True)
    seaman_book_place_of_issue = models.CharField(max_length=100, null=True, blank=True)
    seaman_book_attachment = models.FileField(upload_to='seaman_books/', blank=True, null=True)

    other_seaman_book_no = models.CharField(max_length=50, null=True, blank=True)
    other_seaman_book_issue_date = models.DateField(null=True, blank=True)
    other_seaman_book_expiry_date = models.DateField(null=True, blank=True)
    other_seaman_book_issued_by = models.CharField(max_length=100, null=True, blank=True)
    other_seaman_book_place_of_issue = models.CharField(max_length=100, null=True, blank=True)
    other_seaman_book_attachment = models.FileField(upload_to='other_seaman_books/', blank=True, null=True)

    e_reg_no = models.CharField(max_length=50, null=True, blank=True)
    license_no = models.CharField(max_length=50, null=True, blank=True)

    # Professional Qualification / Certificate of Competency
    COC_CERTIFICATE_CHOICES = [
        ('Master', 'Master'),
        ('Chief Mate', 'Chief Mate'),
        ('Chief Officer', 'Chief Officer'),
        ('2nd Officer', '2nd Officer'),
        ('3rd Officer', '3rd Officer'),
        ('Marine Chief Eng.', 'Marine Chief Eng.'),
        ('2nd Marine Eng.', '2nd Marine Eng.'),
        ('3rd Marine Eng.', '3rd Marine Eng.'),
        ('Electro-Technical Officer', 'Electro-Technical Officer'),
        ('Gmdss General Operator', 'Gmdss General Operator'),
    ]
    coc_certificate_name = models.CharField(max_length=100, choices=COC_CERTIFICATE_CHOICES, blank=True, null=True)
    coc_certificate_number = models.CharField(max_length=50, blank=True, null=True)
    coc_issue_date = models.DateField(blank=True, null=True)
    coc_expiry_date = models.DateField(blank=True, null=True)
    coc_issued_by = models.CharField(max_length=100, default="EAMS")
    coc_issued_at = models.CharField(max_length=100, default="Alex.")

    goc_certificate_number = models.CharField(max_length=50, blank=True, null=True)
    goc_issue_date = models.DateField(blank=True, null=True)
    goc_expiry_date = models.DateField(blank=True, null=True)
    goc_issued_by = models.CharField(max_length=100, default="NTRA")
    goc_issued_at = models.CharField(max_length=100, default="Cairo")

    # Next of Kin / Emergency Contact
    next_of_kin_full_name = models.CharField(max_length=255, blank=True, null=True)
    next_of_kin_relationship = models.CharField(max_length=100, blank=True, null=True)
    next_of_kin_address_country = models.CharField(max_length=255, blank=True, null=True)
    next_of_kin_phone = models.CharField(max_length=50, blank=True, null=True)
    next_of_kin_phone2 = models.CharField(max_length=50, blank=True, null=True)
    next_of_kin_email = models.EmailField(blank=True, null=True)

    # Health Certificates & Vaccinations
    health_flag_state = models.CharField(max_length=100, blank=True, null=True)
    health_number = models.CharField(max_length=100, blank=True, null=True)
    health_issue_date = models.DateField(blank=True, null=True)
    health_expiry_date = models.DateField(blank=True, null=True)
    health_issued_by = models.CharField(max_length=255, blank=True, null=True)
    health_issued_at = models.CharField(max_length=255, blank=True, null=True)

    international_medical_number = models.CharField(max_length=100, blank=True, null=True)
    international_medical_issue_date = models.DateField(blank=True, null=True)
    international_medical_expiry_date = models.DateField(blank=True, null=True)
    international_medical_no_expiry = models.BooleanField(
        default=False,
        help_text="True when the certificate has no expiry (e.g. 'Valid for life long').",
    )

    yellow_fever_number = models.CharField(max_length=100, blank=True, null=True)
    yellow_fever_issue_date = models.DateField(blank=True, null=True)
    yellow_fever_expiry_date = models.DateField(blank=True, null=True)
    yellow_fever_no_expiry = models.BooleanField(
        default=False,
        help_text="True when the certificate has no expiry (e.g. 'Valid for life long').",
    )

    cholera_number = models.CharField(max_length=100, blank=True, null=True)
    cholera_issue_date = models.DateField(blank=True, null=True)
    cholera_expiry_date = models.DateField(blank=True, null=True)
    cholera_no_expiry = models.BooleanField(
        default=False,
        help_text="True when the certificate has no expiry (e.g. 'Valid for life long').",
    )

    # COVID-19 Vaccination
    covid_vaccine_name = models.CharField(max_length=100, blank=True, null=True)
    covid_first_dose = models.DateField(blank=True, null=True)
    covid_second_dose = models.DateField(blank=True, null=True)
    covid_other_doses_or_remarks = models.TextField(blank=True, null=True)

    # New fields from Word document
    overall_size = models.CharField(max_length=50, blank=True, null=True, choices=SIZE_CHOICES)
    shirt_size = models.CharField(max_length=50, blank=True, null=True, choices=SIZE_CHOICES)
    trouser_size = models.CharField(max_length=50, blank=True, null=True)
    shoes_size = models.CharField(max_length=50, blank=True, null=True)
    english_language_level = models.CharField(max_length=50, blank=True, null=True)
    other_language = models.CharField(max_length=50, blank=True, null=True)
    other_language_level = models.CharField(max_length=50, blank=True, null=True)
    disease_history = models.TextField(blank=True, null=True)
    accident_history = models.TextField(blank=True, null=True)
    psychiatric_treatment_history = models.TextField(blank=True, null=True)
    addiction_history = models.TextField(blank=True, null=True)
    declaration_consent = models.BooleanField(default=False)
    declaration_date = models.DateField(blank=True, null=True)
    declaration_place = models.CharField(max_length=100, blank=True, null=True)
    initial_assessment_comments = models.TextField(blank=True, null=True)
    responsible_person_name = models.CharField(max_length=100, blank=True, null=True)
    assessment_date = models.DateField(blank=True, null=True)

    salary = models.CharField(max_length=100, blank=True, null=True)
    marlins_test_result = models.CharField(max_length=100, blank=True, null=True)
    marlins_test_issued_date = models.DateField(null=True, blank=True)
    marlins_test_issued_at = models.CharField(max_length=100, blank=True, null=True)
    marlins_test_issued_by = models.CharField(max_length=100, blank=True, null=True)
    marlins_test_attachment = models.FileField(upload_to='marlins_tests/', blank=True, null=True)

    ces_test_result = models.CharField(max_length=100, blank=True, null=True)
    ces_test_issued_date = models.DateField(null=True, blank=True)
    ces_test_issued_at = models.CharField(max_length=100, blank=True, null=True)
    ces_test_issued_by = models.CharField(max_length=100, blank=True, null=True)
    ces_test_attachment = models.FileField(upload_to='ces_tests/', blank=True, null=True)

    certificates = models.ManyToManyField(Certificate, blank=True)
    codes = models.ManyToManyField(Rank, blank=True)

    # Auth & Permissions
    ROLE_CHOICES = [
        ('Admin', 'Admin'),
        ('HR Manager', 'HR Manager'),
        ('Recruiter', 'Recruiter'),
        ('Employee', 'Employee'),
        ('Crew', 'Crew'),
    ]
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='Employee')
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)

    # Extra API capabilities an Admin granted to this account, ON TOP OF
    # what its role already allows. A list of keys from
    # api.capabilities.PERMISSION_CATALOG -- e.g. ["finance.view"].
    #
    # Additive only: a grant can widen access, never narrow it, and it
    # never lets the account change anybody's role or touch the
    # authority-bearing fields. See api/capabilities.py.
    granted_permissions = models.JSONField(default=list, blank=True)

    # Phone-verification (SMS OTP) — populated when the seafarer verifies
    # ownership of the phone number on file. is_phone_verified=True is
    # required by /api/auth/phone-login/. otp_code + otp_expires_at are
    # written by /api/auth/request-otp/ and /ai/parse/ (initial OTP),
    # consumed by /api/auth/verify-otp/.
    is_phone_verified = models.BooleanField(default=False)
    otp_code = models.CharField(max_length=10, blank=True, null=True)
    otp_expires_at = models.DateTimeField(null=True, blank=True)

    # Set-password welcome email — timestamp of when we sent the
    # "click here to set your password" email for this user. Used
    # by CVSubmissionViewSet.perform_create to suppress duplicate
    # welcome emails when admins create multiple CVSubmissions
    # for the same seafarer. NULL = never sent.
    welcome_email_sent_at = models.DateTimeField(null=True, blank=True)

    generated_id = models.CharField(max_length=12, unique=True, null=True, blank=True, help_text="Auto-generated 12-digit ID")

    # Synced from Document
    title = models.CharField(max_length=255, null=True, blank=True, help_text="Synced from Document title")
    file = models.FileField(upload_to="user_files/", null=True, blank=True, help_text="Synced from Document file")
    position = models.CharField(max_length=100, null=True, blank=True, help_text="Synced from Document position")

    objects = CustomUserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["first_name"]

    class Meta:
        ordering = ['-created_at']
        verbose_name = "User"
        verbose_name_plural = "Users"

    def __str__(self):
        return self.email

    @property
    def full_name(self):
        """
        Canonical full name: first_name + middle_name, joined with a
        single space and stripped. Falls back to first_name if
        middle_name is empty.

        Use this anywhere the UI wants to display a single name string.
        Do NOT concatenate `first_name` and `middle_name` in the
        frontend or in another serializer — the API now exposes
        `full_name` for that, and double-concatenating it (the old
        pattern in `Users.jsx`) created visible duplication for users
        whose first_name already contained the merged string.
        """
        return f"{self.first_name or ''} {self.middle_name or ''}".strip()

    def has_set_password(self):
        """
        True when this account has a password that somebody can actually
        use to sign in.

        Django's own `has_usable_password()` is NOT enough here: it only
        checks that the stored value is not the "unusable" marker
        ("!..."), but the model default for a password that was never
        set is the EMPTY STRING -- and `has_usable_password()` reports
        the empty string as usable while `check_password()` can never
        succeed with it.

        Accounts created from the dashboard's "add user" form land in
        exactly that state: that form has no password field, so the
        account is created with an empty password and the owner cannot
        sign in until an admin sets one.

        Used to decide whether a staff promotion needs to hand out the
        default staff password (see UsersSerializer.update()).
        """
        password = self.password or ''
        if not password:
            return False
        if password.startswith('!'):
            # Django's UNUSABLE_PASSWORD_PREFIX -- set_password(None).
            return False
        return True

    def get_effective_status(self):
        """
        Return the effective availability status for this user.

        Resolution order (first match wins):
          1. If the admin has set VACATION              -> 'VACATION'
          2. If the admin has set MEDICAL_VACATION     -> 'MEDICAL_VACATION'
          3. If the user is staff (Admin / HR Manager /
             Recruiter)                                -> 'ON_SITE'
          4. If the user has any Active or Signed
             contract whose sign_off_date is null or
             in the future                            -> 'ON_BOARD'
          5. If the user has no contract history at
             all (never been placed)                  -> 'NEW_APPLICANT'
          6. Otherwise                                 -> 'ON_SITE'

        Manual overrides (1, 2) always win over the contract-derived
        values (4, 5) so an admin can flag a user as on vacation
        even if they technically have an open contract.

        Rule 3 exists because staff never hold ship contracts -- without
        it every staff account resolved to NEW_APPLICANT and the dashboard
        showed the admin and the HR managers as pending applicants.
        """
        stored = (self.user_status or "").strip()
        if stored == User_Status.VACATION:
            return User_Status.VACATION
        if stored == User_Status.MEDICAL_VACATION:
            return User_Status.MEDICAL_VACATION

        # Staff accounts (Admin / HR Manager / Recruiter) are part of the
        # team, not applicants. They never hold ship contracts, so the
        # contract-derived rules below would mark EVERY one of them
        # NEW_APPLICANT -- which is exactly what happened to admin@ and
        # both of the HR Managers: they all showed up as pending
        # applicants in the dashboard.
        if (self.role or "").strip() in STAFF_ROLES:
            return User_Status.ON_SITE

        # Lazy import: api.models is imported by lots of things, and
        # Contract lives in the same module so it's already loaded.
        try:
            active_contracts = self.contracts.filter(
                status__in=("Active", "Signed"),
            )
        except Exception:
            active_contracts = None
        if active_contracts is not None:
            from django.utils import timezone as _tz
            today = _tz.localdate()
            on_board = active_contracts.filter(
                sign_off_date__isnull=True,
            ) | active_contracts.filter(sign_off_date__gte=today)
            if on_board.exists():
                return User_Status.ON_BOARD

        # No active contract. If they have NO contract history at all
        # (Draft / Cancelled / Completed / nothing) they're a fresh
        # applicant. Otherwise they finished a contract and are back
        # to "free" = ON_SITE.
        if not self.contracts.exists():
            return User_Status.NEW_APPLICANT
        return User_Status.ON_SITE


# =====================
# COMPANY MODEL
# =====================
class Company(models.Model):
    """Company/Client Management"""
    COMPANY_TYPE_CHOICES = [
        ('Ship Owner', 'Ship Owner'),
        ('Ship Manager', 'Ship Manager'),
        ('Crewing Agency', 'Crewing Agency'),
        ('Training Center', 'Training Center'),
        ('Other', 'Other'),
    ]
    STATUS_CHOICES = [
        ('Active', 'Active'),
        ('Inactive', 'Inactive'),
        ('Prospect', 'Prospect'),
    ]

    name = models.CharField(max_length=255)
    company_type = models.CharField(max_length=50, choices=COMPANY_TYPE_CHOICES, default='Ship Owner')
    email = models.EmailField(blank=True, null=True)
    phone = models.CharField(max_length=50, blank=True, null=True)
    address = models.TextField(blank=True, null=True)
    country = models.CharField(max_length=100, blank=True, null=True)
    website = models.URLField(blank=True, null=True)
    contact_person = models.CharField(max_length=255, blank=True, null=True)
    contact_person_email = models.EmailField(blank=True, null=True)
    contact_person_phone = models.CharField(max_length=50, blank=True, null=True)
    contact_phone = models.CharField(max_length=50, blank=True, null=True)
    owner = models.CharField(max_length=255, blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    open_positions = models.IntegerField(default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Active')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "Companies"
        ordering = ['name']

    def __str__(self):
        return self.name


# =====================
# CONTRACT MODEL
# =====================
class Contract(models.Model):
    """Contract Management"""
    CONTRACT_STATUS = [
        ('Active', 'Active'),
        ('Completed', 'Completed'),
        ('Expired', 'Expired'),
        ('Pending', 'Pending'),
        ('Signed', 'Signed'),
        ('Pending Signature', 'Pending Signature'),
        ('Draft', 'Draft'),
        ('Cancelled', 'Cancelled'),
    ]
    CURRENCY_CHOICES = [
        ('USD', 'US Dollar'),
        ('EUR', 'Euro'),
        ('GBP', 'British Pound'),
        ('EGP', 'Egyptian Pound'),
    ]

    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='contracts')
    ship = models.ForeignKey('ships.Ship', on_delete=models.SET_NULL, null=True, blank=True, related_name='contracts')
    company = models.ForeignKey('companies.Company', on_delete=models.SET_NULL, null=True, blank=True, related_name='api_contracts')
    rank = models.ForeignKey(Rank, on_delete=models.SET_NULL, null=True)
    job_position = models.ForeignKey('companies.JobOrderPosition', on_delete=models.SET_NULL, null=True, blank=True, related_name='contracts')

    sign_on_date = models.DateField()
    sign_off_date = models.DateField(null=True, blank=True)
    duration = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Contract duration in months (e.g. 6, 9, 12). May be derived from sign_on_date / sign_off_date if not set explicitly.",
    )
    salary = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, default='USD')
    
    # Contract Details (Workflow Step 6)
    repatriation_terms = models.TextField(blank=True, null=True, help_text="Terms regarding repatriation rights")
    leave_pay_terms = models.TextField(blank=True, null=True, help_text="Details on leave pay calculation")
    
    status = models.CharField(max_length=20, choices=CONTRACT_STATUS, default='Pending')

    signed_file = models.FileField(upload_to='contracts/signed/', null=True, blank=True)
    signed_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-sign_on_date']

    def __str__(self):
        return f"{self.user.email} on {self.ship.ship_name} ({self.sign_on_date})"


# =====================
# INTERVIEW MODEL
# =====================
class Interview(models.Model):
    """Interview Scheduling and Management"""
    INTERVIEW_TYPE_CHOICES = [
        ('Phone', 'Phone'),
        ('Video', 'Video'),
        ('In-Person', 'In-Person'),
        ('Technical', 'Technical'),
    ]
    STATUS_CHOICES = [
        ('Scheduled', 'Scheduled'),
        ('Completed', 'Completed'),
        ('Cancelled', 'Cancelled'),
        ('Rescheduled', 'Rescheduled'),
        ('No Show', 'No Show'),
    ]
    RESULT_CHOICES = [
        ('Pending', 'Pending'),
        ('Passed', 'Passed'),
        ('Failed', 'Failed'),
        ('On Hold', 'On Hold'),
    ]

    candidate = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='interviews')
    company = models.ForeignKey('companies.Company', on_delete=models.SET_NULL, null=True, blank=True, related_name='api_interviews')
    position = models.ForeignKey(Rank, on_delete=models.SET_NULL, null=True, blank=True)

    scheduled_date = models.DateField()
    scheduled_time = models.TimeField()
    duration_minutes = models.IntegerField(default=30)

    interview_type = models.CharField(max_length=20, choices=INTERVIEW_TYPE_CHOICES, default='Video')
    location = models.CharField(max_length=255, blank=True, null=True)
    meeting_link = models.URLField(blank=True, null=True)

    interviewer_name = models.CharField(max_length=255, blank=True, null=True)
    interviewer_email = models.EmailField(blank=True, null=True)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Scheduled')
    result = models.CharField(max_length=20, choices=RESULT_CHOICES, default='Pending')
    notes = models.TextField(blank=True, null=True)
    feedback = models.TextField(blank=True, null=True)

    created_by = models.ForeignKey(Users, on_delete=models.SET_NULL, null=True, related_name='created_interviews')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-scheduled_date', '-scheduled_time']

    def __str__(self):
        return f"Interview: {self.candidate.email} - {self.scheduled_date}"


# =====================
# CV SUBMISSION MODEL
# =====================
class CVSubmission(models.Model):
    """CV/Application Submissions"""
    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Under Review', 'Under Review'),
        ('Interviewed', 'Interviewed'),
        ('Shortlisted', 'Shortlisted'),
        ('Approved', 'Approved'),
        ('Rejected', 'Rejected'),
        ('Hired', 'Hired'),
    ]

    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='cv_submissions')
    company = models.ForeignKey('companies.Company', on_delete=models.SET_NULL, null=True, blank=True, related_name='api_cv_submissions')
    ship = models.ForeignKey('ships.Ship', on_delete=models.SET_NULL, null=True, blank=True, related_name='cv_submissions')
    position = models.ForeignKey(Rank, on_delete=models.SET_NULL, null=True, blank=True)
    job_position = models.ForeignKey('companies.JobOrderPosition', on_delete=models.SET_NULL, null=True, blank=True, related_name='cv_submissions')

    cv_file = models.FileField(upload_to='cv_submissions/', null=True, blank=True)
    cover_letter = models.TextField(blank=True, null=True)
    experience_years = models.IntegerField(default=0)
    expected_salary = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    availability_date = models.DateField(null=True, blank=True)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending')
    submitted_date = models.DateTimeField(auto_now_add=True)

    reviewed_by = models.ForeignKey(Users, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_submissions')
    reviewed_date = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, null=True)
    rating = models.IntegerField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-submitted_date']

    def __str__(self):
        return f"CV: {self.user.email} - {self.position}"


class Reference(models.Model):
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='references')
    company_name = models.CharField(max_length=255)
    position = models.CharField(max_length=255)
    name = models.CharField(max_length=255)
    tel = models.CharField(max_length=50)
    email = models.EmailField()

    def __str__(self):
        return f"Reference for {self.user.email} from {self.company_name}"


class SeaService(models.Model):
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='sea_services')
    company_name = models.CharField(max_length=255, blank=True, default='')
    rank = models.CharField(max_length=255, blank=True, default='')
    vessel_name_imo = models.CharField(max_length=255, blank=True, default='')
    vessel_name = models.CharField(max_length=255, blank=True, default='', help_text='Vessel Name')
    imo_number = models.CharField(max_length=50, blank=True, default='', help_text='IMO Number')
    flag = models.CharField(max_length=100, blank=True, default='')
    signed_on = models.DateField(blank=True, null=True)
    signed_off = models.DateField(blank=True, null=True)
    period = models.CharField(max_length=100, blank=True, default='')
    vessel_type = models.CharField(max_length=100, blank=True, default='')
    
    # Separate ship detail fields
    dwt = models.CharField(max_length=100, blank=True, default='', help_text='Deadweight Tonnage')
    grt = models.CharField(max_length=100, blank=True, default='', help_text='Gross Register Tonnage')
    engine_type = models.CharField(max_length=100, blank=True, default='', help_text='Engine Type')
    bh = models.CharField(max_length=100, blank=True, default='', help_text='Brake Horsepower')
    kw = models.CharField(max_length=100, blank=True, default='', help_text='Kilowatts')
    
    file = models.FileField(
        upload_to='sea_services/',
        validators=[FileExtensionValidator(allowed_extensions=['pdf', 'docx', 'doc', 'jpg', 'jpeg', 'png'])],
        blank=True, null=True
    )
    reason_for_sign_off = models.CharField(max_length=255, blank=True, default='')

    def __str__(self):
        return f"Sea service for {self.user.email} on {self.vessel_name}"

    class Meta:
        # Default ordering: signed_on ASC (oldest first), then id ASC
        # as a stable tiebreaker. A seafarer's career reads naturally
        # chronologically from their earliest vessel to the most
        # recent one — descending order (newest-first) made the
        # timeline read bottom-to-top, which the form-side UI kept
        # reporting as "not automatically arranged". The viewset
        # queryset (SeaServiceViewSet) does not override this, so
        # every endpoint that returns sea service rows picks up
        # the change automatically.
        #
        # ``id`` is the secondary key so the order is deterministic
        # even when two records share a signed_on date (e.g. crew
        # changes that happen on the same day across multiple
        # vessels during a yard stay).
        ordering = ['signed_on', 'id']


class BlacklistRecord(models.Model):
    """
    Step 3D: Check blacklist, disciplinary records
    """
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='blacklist_records')
    reason = models.TextField()
    date_added = models.DateField(auto_now_add=True)
    added_by = models.ForeignKey(Users, on_delete=models.SET_NULL, null=True, related_name='added_blacklist_records')
    is_active = models.BooleanField(default=True)
    
    def __str__(self):
        return f"Blacklist: {self.user.email} - {self.reason[:20]}"


class PerformanceAppraisal(models.Model):
    """
    Step 10D: Collect performance feedback
    Step 3D: Previous performance appraisals
    """
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='appraisals')
    vessel_name = models.CharField(max_length=255)
    appraisal_date = models.DateField()
    
    rating = models.PositiveIntegerField(help_text="1 to 5 scale", default=3)
    comments = models.TextField(blank=True)
    
    evaluator_name = models.CharField(max_length=255, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['-appraisal_date']

    def __str__(self):
        return f"Appraisal for {self.user.email} ({self.rating}/5) on {self.vessel_name}"


# =====================
# DOCUMENT MODEL
# =====================
class AdminAttachment(models.Model):
    """
    Admin-uploaded file (image / PDF / DOCX) attached to a specific
    seafarer (Users) and optionally to a specific CVSubmission.

    The earlier `Document` model was contract-scoped (`Document.contract`
    FK), which meant admin uploads lived on the contract, not on the
    seafarer. Per project policy (2026-09-06) admin attachments are
    PERSON-scoped (Users) with an optional CV submission link, so the
    same admin upload can be referenced from the user's profile, the
    CV edit modal, the contract list — anywhere the admin needs to
    hang files off a specific person.

    `uploaded_by` records the admin user that put the file there, so
    the UI can later show "uploaded by Admin X on 2026-09-06".

    The file is validated at the serializer level for the allowed
    content types (PDF, DOCX, common image formats). See
    AdminAttachmentSerializer.validate_file.
    """
    user = models.ForeignKey(
        'Users',
        on_delete=models.CASCADE,
        related_name='admin_attachments',
        help_text='The seafarer this admin attachment belongs to.',
    )
    cv_submission = models.ForeignKey(
        'CVSubmission',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='admin_attachments',
        help_text='Optional CV submission this attachment was created against.',
    )
    uploaded_by = models.ForeignKey(
        'Users',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='admin_attachments_uploaded',
        help_text='The admin user who uploaded this file.',
    )
    title = models.CharField(
        max_length=200,
        blank=True,
        help_text='Optional human-readable title. If empty, the file name is used.',
    )
    file = models.FileField(
        upload_to='admin_attachments/',
        help_text='The uploaded file (PDF / DOCX / image).',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', '-created_at']),
            models.Index(fields=['cv_submission']),
        ]

    def __str__(self):
        return f"{self.title or self.file.name} (user={self.user_id})"

    @property
    def filename(self):
        return self.file.name.split('/')[-1] if self.file else ''

    @property
    def content_type(self):
        """Best-effort MIME type detection.

        Tries in order:
          1. The content_type cached on the FieldFile (from the
             upload). This is what the browser / client sent
             with the upload and is the most reliable source.
          2. A small in-process fallback map for extensions that
             the OS mimetypes DB doesn't know about (notably
             .docx on minimal Windows installs where the stdlib
             mimetypes registry is too thin to know
             application/vnd.openxmlformats-...).
          3. mimetypes.guess_type from the filename.
          4. Empty string if all else fails.
        """
        if not self.file:
            return ''
        cached = getattr(self.file, "content_type", None)
        if cached:
            return cached
        ext = (self.file.name.rsplit(".", 1)[-1] or "").lower()
        fallback = {
            "pdf":  "application/pdf",
            "doc":  "application/msword",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "jpg":  "image/jpeg",
            "jpeg": "image/jpeg",
            "png":  "image/png",
            "gif":  "image/gif",
            "webp": "image/webp",
        }
        if ext in fallback:
            return fallback[ext]
        import mimetypes
        return mimetypes.guess_type(self.file.name)[0] or ''

    @property
    def size_bytes(self):
        try:
            return self.file.size
        except (ValueError, OSError):
            return 0


class Document(models.Model):
    """
    Document model for storing user uploaded files (PDF/DOCX).

    `user` is the applicant whose CV the document represents. `contract`
    is the contract this admin-uploaded attachment belongs to. At least
    one of them should be set; the API rejects POSTs that supply
    neither (see `DocumentViewSet.perform_create`).
    """
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='documents', null=True, blank=True)
    title = models.CharField(max_length=255)
    file = models.FileField(
        upload_to='documents/',
        validators=[FileExtensionValidator(allowed_extensions=['pdf', 'docx'])],
        null=True,
        blank=True
    )
    company = models.ForeignKey('companies.Company', on_delete=models.SET_NULL, null=True, blank=True, related_name='documents')
    job_position = models.ForeignKey('companies.JobOrderPosition', on_delete=models.SET_NULL, null=True, blank=True, related_name='documents')
    contract = models.ForeignKey(
        'api.Contract',
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name='admin_attachments',
    )
    
    POSITION_CHOICES = [
        ('Master / Captain', 'Master / Captain'),
        ('Staff Captain', 'Staff Captain'),
        ('Chief Officer / Chief Mate', 'Chief Officer / Chief Mate'),
        ('Second Officer', 'Second Officer'),
        ('Third Officer', 'Third Officer'),
        ('Dynamic Positioning Operator (DPO)', 'Dynamic Positioning Operator (DPO)'),
        ('ROV Supervisor', 'ROV Supervisor'),
        ('Offshore Installation Manager', 'Offshore Installation Manager'),
        ('Deck Cadet', 'Deck Cadet'),
        ('Bosun', 'Bosun'),
        ('ABLE SEAFARER DECK', 'ABLE SEAFARER DECK'),
        ('Able Seaman (AB)', 'Able Seaman (AB)'),
        ('Ordinary Seaman (OS)', 'Ordinary Seaman (OS)'),
        ('Carpenter', 'Carpenter'),
        ('Pumpman', 'Pumpman'),
        ('Crane Operator', 'Crane Operator'),
        ('Water and Pool', 'Water and Pool'),
        ('Security Guard', 'Security Guard'),
        ('Life Guard', 'Life Guard'),
        ('Upholsterer', 'Upholsterer'),
        ('Doctor', 'Doctor'),
        ('Hotel Director', 'Hotel Director'),
        ('Assistant Hotel Director', 'Assistant Hotel Director'),
        ('Purser', 'Purser'),
        ('Assistant Purser', 'Assistant Purser'),
        ('Food & Beverage Manager', 'Food & Beverage Manager'),
        ('Executive Chef', 'Executive Chef'),
        ('Chief Housekeeper', 'Chief Housekeeper'),
        ('Guest Services Manager', 'Guest Services Manager'),
        ('Restaurant Manager', 'Restaurant Manager'),
        ('Head Waiter', 'Head Waiter'),
        ('Waiter', 'Waiter'),
        ('F&B attendant', 'F&B attendant'),
        ('Bartender', 'Bartender'),
        ('Cabin Steward', 'Cabin Steward'),
        ('Laundryman', 'Laundryman'),
        ('Cook', 'Cook'),
        ('2nd Cook', '2nd Cook'),
        ('3rd Cook', '3rd Cook'),
        ('Assistant Cook', 'Assistant Cook'),
        ('Baker', 'Baker'),
        ('Assistant Baker', 'Assistant Baker'),
        ('Pastry', 'Pastry'),
        ('Assistant pastry', 'Assistant pastry'),
        ('Butcher', 'Butcher'),
        ('Steward', 'Steward'),
        ('Utility Galley', 'Utility Galley'),
        ('Tour Expert', 'Tour Expert'),
        ('Photographer', 'Photographer'),
        ('Chief Engineer', 'Chief Engineer'),
        ('Second Engineer', 'Second Engineer'),
        ('Third Engineer', 'Third Engineer'),
        ('Fourth Engineer', 'Fourth Engineer'),
        ('ETO', 'ETO'),
        ('2ND ETO', '2ND ETO'),
        ('3RD ETO', '3RD ETO'),
        ('ELECTRICAL ENGINEER', 'ELECTRICAL ENGINEER'),
        ('Refrigeration Engineer', 'Refrigeration Engineer'),
        ('HVAC Engineer', 'HVAC Engineer'),
        ('Engine Cadet', 'Engine Cadet'),
        ('Gas Engineer', 'Gas Engineer'),
        ('Cargo Engineer', 'Cargo Engineer'),
        ('Reliquefaction Engineer', 'Reliquefaction Engineer'),
        ('Motorman', 'Motorman'),
        ('Mechanic', 'Mechanic'),
        ('Assistant Mechanic', 'Assistant Mechanic'),
        ('Oiler', 'Oiler'),
        ('Wiper', 'Wiper'),
        ('Fitter', 'Fitter'),
        ('Welder', 'Welder'),
        ('Plumber', 'Plumber'),
        ('Assistant Plumber', 'Assistant Plumber'),
        ('Electrician', 'Electrician'),
        ('2nd Electrician', '2nd Electrician'),
        ('3rd Electrician', '3rd Electrician'),
        ('Assistant Electrician', 'Assistant Electrician'),
        ('Trainee Electrician', 'Trainee Electrician'),
        ('AC Technician', 'AC Technician'),
        ('Senior Accommodation Repairman', 'Senior Accommodation Repairman'),
        ('junior Accommodation Repairman', 'junior Accommodation Repairman'),
        ('Other', 'Other'),
    ]

    name = models.CharField(max_length=255, help_text="Name of the person", null=True, blank=True)
    email = models.EmailField(help_text="Email address", null=True, blank=True)
    phone_number = models.CharField(max_length=50, help_text="Phone number", null=True, blank=True)
    position = models.CharField(
        max_length=100,
        help_text="Position/Rank",
        null=True, 
        blank=True
    )
    position_id = models.IntegerField(
        null=True, 
        blank=True,
        help_text="Position ID from frontend or Rank table"
    )

    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Active', 'Active'),
        ('Blacklist', 'Blacklist'),
    ]
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='Pending',
        help_text="Document status"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.title} ({self.user.email})"


# =====================
# LANGUAGE MODEL
# =====================
class UserLanguage(models.Model):
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='user_languages')
    language = models.CharField(max_length=100)
    general_remarks = models.TextField(blank=True, null=True)
    
    # Proficiency Levels
    SPEAKING_CHOICES = [
        ('Elementary', 'Elementary'),
        ('Intermediate', 'Intermediate'),
        ('Advanced', 'Advanced'),
        ('Native', 'Native'),
    ]
    WRITING_CHOICES = [
        ('Elementary', 'Elementary'),
        ('Intermediate', 'Intermediate'),
        ('Advanced', 'Advanced'),
        ('Native', 'Native'),
    ]
    READING_CHOICES = [
        ('Elementary', 'Elementary'),
        ('Intermediate', 'Intermediate'),
        ('Advanced', 'Advanced'),
        ('Native', 'Native'),
    ]
    
    speaking_level = models.CharField(max_length=50, choices=SPEAKING_CHOICES, blank=True, null=True)
    writing_level = models.CharField(max_length=50, choices=WRITING_CHOICES, blank=True, null=True)
    reading_level = models.CharField(max_length=50, choices=READING_CHOICES, blank=True, null=True)
    
    # CEFR Level
    CEFR_CHOICES = [
        ('A1', 'A1'),
        ('A2', 'A2'),
        ('B1', 'B1'),
        ('B2', 'B2'),
        ('C1', 'C1'),
        ('C2', 'C2'),
    ]
    cefr_level = models.CharField(max_length=10, choices=CEFR_CHOICES, blank=True, null=True)
    cefr_description = models.TextField(blank=True, null=True, help_text="Description of selected CEFR Level")
    
    attachment = models.FileField(upload_to='languages/', blank=True, null=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.language} ({self.user.email})"


# =====================
# NEXT OF KIN MODEL
# =====================
class NextOfKin(models.Model):
    """Emergency Contact / Next of Kin - multiple per user"""
    RELATIONSHIP_CHOICES = [
        ('Father', 'Father'),
        ('Mother', 'Mother'),
        ('Brother', 'Brother'),
        ('Sister', 'Sister'),
        ('Wife', 'Wife'),
        ('Husband', 'Husband'),
        ('Son', 'Son'),
        ('Daughter', 'Daughter'),
        ('Uncle', 'Uncle'),
        ('Aunt', 'Aunt'),
        ('Friend', 'Friend'),
        ('Other', 'Other'),
    ]

    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='next_of_kins')
    full_name = models.CharField(max_length=255)
    relationship = models.CharField(max_length=100, choices=RELATIONSHIP_CHOICES)
    address_country = models.CharField(max_length=255, blank=True, null=True)
    phone = models.CharField(max_length=50)
    phone2 = models.CharField(max_length=50, blank=True, null=True)
    email = models.EmailField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Next of Kin"
        verbose_name_plural = "Next of Kin"

    def __str__(self):
        return f"{self.full_name} ({self.relationship}) - {self.user.email}"



# =====================
# PERSONAL DOCUMENT MODEL
# =====================
class PersonalDocument(models.Model):
    """Travel/Personal Documents"""
    DOCUMENT_TYPE_CHOICES = [
        ("Australian Visa Crew", "Australian Visa Crew"),
        ("Bahamas Seaman's Book", "Bahamas Seaman's Book"),
        ("Belize Seaman's Book", "Belize Seaman's Book"),
        ("Bermuda Seaman's Book", "Bermuda Seaman's Book"),
        ("Brazil", "Brazil"),
        ("China", "China"),
        ("Cyprus", "Cyprus"),
        ("Eu National Id", "Eu National Id"),
        ("Exit Interview", "Exit Interview"),
        ("Germany Visa D", "Germany Visa D"),
        ("Italian Visa D", "Italian Visa D"),
        ("Liberian Seaman's Book", "Liberian Seaman's Book"),
        ("Local Id Card", "Local Id Card"),
        ("Luxembourg Seaman's Book", "Luxembourg Seaman's Book"),
        ("Palau Seaman's Book", "Palau Seaman's Book"),
        ("Panama Seaman's Book", "Panama Seaman's Book"),
        ("Passport", "Passport"),
        ("Permesso Soggiorno Permanente", "Permesso Soggiorno Permanente"),
        ("Permesso Soggiorno Temporaneo", "Permesso Soggiorno Temporaneo"),
        ("Personal Record Sheet", "Personal Record Sheet"),
        ("Residence Certificate", "Residence Certificate"),
        ("Saudi Arabia", "Saudi Arabia"),
        ("Schengen Visa", "Schengen Visa"),
        ("Seafarers' Id. Doc. Ilo 185", "Seafarers' Id. Doc. Ilo 185"),
        ("Seaman's Book", "Seaman's Book"),
        ("Seaman's Book/Card Or Id", "Seaman's Book/Card Or Id"),
        ("Turkey", "Turkey"),
        ("U.K. Seaman's Book", "U.K. Seaman's Book"),
        ("UAE", "UAE"),
        ("US Visa B1/B2", "US Visa B1/B2"),
        ("US Visa C1/D", "US Visa C1/D"),
    ]

    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='personal_documents')
    document_type = models.CharField(max_length=100, choices=DOCUMENT_TYPE_CHOICES)

    document_number = models.CharField(max_length=50, blank=True, null=True)
    issue_date = models.DateField(blank=True, null=True)
    expiry_date = models.DateField(blank=True, null=True)
    issuing_country = models.CharField(max_length=100, blank=True, null=True)
    issued_by = models.CharField(max_length=255, blank=True, null=True, help_text="Authority or entity that issued the document")
    place_of_issue = models.CharField(max_length=255, blank=True, null=True, help_text="City or office where the document was issued")

    file = models.FileField(
        upload_to='personal_documents/',
        validators=[FileExtensionValidator(allowed_extensions=['pdf', 'docx', 'doc', 'jpg', 'jpeg', 'png'])],
        blank=True,
        null=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # One PersonalDocument row per (user, document_type) pair.
        # The Sakr-template parser (SeafarerApplicationSerializer.update)
        # and the /api/parse/ endpoint both feed this model — without
        # this constraint, duplicate rows slip in whenever the parsed
        # table has the same document type listed twice (which happens
        # for some real Sakr CVs because the source form's travel-doc
        # table is repeated on the same page in OCR output), and the
        # serializer's ``update_or_create`` can be bypassed by older code
        # paths that call ``.create()`` directly. Pair it with the
        # input-dedup branch in the serializer and the
        # ``dedupe_personal_documents`` management command (which
        # repairs historical rows).
        unique_together = [('user', 'document_type')]
        ordering = ['document_type']

    def __str__(self):
        return f"{self.document_type} - {self.user.email}"


# =====================
# DECLARATION MODEL
# =====================
class Declaration(models.Model):
    """
    Health Declaration for seafarers.
    Tracks medical history and consent information required for sea service.
    """
    user = models.ForeignKey(
        Users, 
        on_delete=models.CASCADE, 
        related_name='declarations',
        help_text="User making the declaration"
    )
    
    # Question 1: Disease History
    has_disease = models.BooleanField(
        default=False,
        help_text="Did you suffer, or presently suffer from, any disease likely to render you unfit for sea service?"
    )
    disease_details = models.TextField(
        blank=True, 
        null=True,
        help_text="If yes, please provide details about the disease"
    )
    
    # Question 2: Accident History
    has_accident = models.BooleanField(
        default=False,
        help_text="Did you suffer any accident which rendered you temporary and/or partially disabled?"
    )
    accident_details = models.TextField(
        blank=True, 
        null=True,
        help_text="If yes, please provide details about the accident"
    )
    
    # Question 3: Psychiatric Treatment
    has_psychiatric_treatment = models.BooleanField(
        default=False,
        help_text="Did you ever undergo psychiatric treatment?"
    )
    psychiatric_treatment_details = models.TextField(
        blank=True, 
        null=True,
        help_text="If yes, please provide details about the psychiatric treatment"
    )
    
    # Question 4: Addiction Status
    has_addiction = models.BooleanField(
        default=False,
        help_text="Are you addicted to alcohol or drugs of any kind?"
    )
    addiction_details = models.TextField(
        blank=True, 
        null=True,
        help_text="If yes, please provide details about the addiction"
    )
    
    # Consent and Declaration Info
    consent_given = models.BooleanField(
        default=False,
        help_text="Whether user has given consent for data processing"
    )
    declaration_place = models.CharField(
        max_length=100, 
        blank=True, 
        null=True,
        help_text="Location where declaration was signed"
    )
    declaration_date = models.DateField(
        blank=True, 
        null=True,
        help_text="Date when declaration was signed"
    )
    signature = models.CharField(
        max_length=255, 
        blank=True, 
        null=True,
        help_text="Digital signature or signature reference"
    )
    
    # Metadata
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = "Declaration"
        verbose_name_plural = "Declarations"
    
    def __str__(self):
        return f"Declaration by {self.user.email} on {self.declaration_date or 'N/A'}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Sync back to the parent user
        if self.user:
            self.user.disease_history = self.disease_details if self.has_disease else ""
            self.user.accident_history = self.accident_details if self.has_accident else ""
            self.user.psychiatric_treatment_history = self.psychiatric_treatment_details if self.has_psychiatric_treatment else ""
            self.user.addiction_history = self.addiction_details if self.has_addiction else ""
            self.user.declaration_place = self.declaration_place
            self.user.declaration_date = self.declaration_date
            self.user.declaration_consent = self.consent_given
            self.user.save(update_fields=[
                'disease_history',
                'accident_history',
                'psychiatric_treatment_history',
                'addiction_history',
                'declaration_place',
                'declaration_date',
                'declaration_consent'
            ])