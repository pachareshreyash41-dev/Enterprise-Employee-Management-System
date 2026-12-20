from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import IntegrityError, models, transaction
from django.db.models.functions import Length
from django.urls import reverse
from django.utils import timezone

from apps.core.models import AuditModel
from apps.core.utils import employee_photo_path

phone_validator = RegexValidator(
    r"^\+?\d{10,15}$", "Enter a valid phone number (10-15 digits, optional leading +)."
)
pan_validator = RegexValidator(r"^[A-Z]{5}[0-9]{4}[A-Z]$", "Enter a valid PAN, e.g. ABCDE1234F.")
ifsc_validator = RegexValidator(r"^[A-Z]{4}0[A-Z0-9]{6}$", "Enter a valid IFSC code, e.g. SBIN0001234.")
account_validator = RegexValidator(r"^\d{9,18}$", "Account number must be 9-18 digits.")


class EmployeeQuerySet(models.QuerySet):
    def active(self):
        return self.filter(status__in=Employee.ACTIVE_STATUSES)

    def with_related(self):
        return self.select_related("department", "manager", "user")


class Employee(AuditModel):
    ID_PREFIX = "EMP"

    class Gender(models.TextChoices):
        MALE = "M", "Male"
        FEMALE = "F", "Female"
        OTHER = "O", "Other"

    class EmploymentType(models.TextChoices):
        FULL_TIME = "full_time", "Full-time"
        PART_TIME = "part_time", "Part-time"
        CONTRACT = "contract", "Contract"
        INTERN = "intern", "Intern"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        ON_LEAVE = "on_leave", "On leave"
        INACTIVE = "inactive", "Inactive"
        TERMINATED = "terminated", "Terminated"

    ACTIVE_STATUSES = (Status.ACTIVE, Status.ON_LEAVE)
    EXIT_STATUSES = (Status.INACTIVE, Status.TERMINATED)

    # --- Identity -----------------------------------------------------------
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="employee",
        help_text="Lets this employee sign in and see their own profile, attendance and payslips.",
    )
    employee_id = models.CharField(max_length=20, unique=True, editable=False, blank=True)

    # --- Personal -----------------------------------------------------------
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    gender = models.CharField(max_length=1, choices=Gender.choices)
    date_of_birth = models.DateField()
    photo = models.ImageField(upload_to=employee_photo_path, blank=True)

    # --- Contact ------------------------------------------------------------
    email = models.EmailField("work email", unique=True)
    phone = models.CharField(max_length=16, validators=[phone_validator])
    emergency_contact_name = models.CharField(max_length=100, blank=True)
    emergency_contact_phone = models.CharField(max_length=16, blank=True, validators=[phone_validator])
    address = models.TextField(blank=True)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=100, blank=True)
    postal_code = models.CharField(max_length=10, blank=True)
    country = models.CharField(max_length=100, default="India")

    # --- Job ----------------------------------------------------------------
    department = models.ForeignKey(
        "departments.Department", on_delete=models.PROTECT, related_name="employees"
    )
    designation = models.CharField(max_length=100)
    manager = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="direct_reports",
        verbose_name="reporting manager",
    )
    employment_type = models.CharField(
        max_length=20, choices=EmploymentType.choices, default=EmploymentType.FULL_TIME
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )
    date_of_joining = models.DateField(default=timezone.localdate)
    date_of_exit = models.DateField(null=True, blank=True)

    # --- Salary & bank (monthly amounts, INR) -------------------------------
    basic_salary = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
        help_text="Monthly basic salary in INR.",
    )
    pan_number = models.CharField("PAN", max_length=10, blank=True, validators=[pan_validator])
    bank_name = models.CharField(max_length=100, blank=True)
    bank_account_number = models.CharField(max_length=18, blank=True, validators=[account_validator])
    ifsc_code = models.CharField("IFSC code", max_length=11, blank=True, validators=[ifsc_validator])

    objects = EmployeeQuerySet.as_manager()

    class Meta:
        ordering = ["employee_id"]
        indexes = [
            models.Index(fields=["status", "department"]),
            models.Index(fields=["last_name", "first_name"]),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.employee_id})"

    def get_absolute_url(self):
        return reverse("employees:detail", args=[self.pk])

    # ------------------------------------------------------------------ ID
    @classmethod
    def generate_employee_id(cls):
        """EMP0001, EMP0002 ... Length ordering keeps EMP10000 after EMP9999."""
        last = (
            cls.objects.filter(employee_id__startswith=cls.ID_PREFIX)
            .annotate(id_length=Length("employee_id"))
            .order_by("-id_length", "-employee_id")
            .values_list("employee_id", flat=True)
            .first()
        )
        number = 0
        if last:
            suffix = last[len(cls.ID_PREFIX):]
            number = int(suffix) if suffix.isdigit() else 0
        return f"{cls.ID_PREFIX}{number + 1:04d}"

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip().lower()

        if self.employee_id:
            return super().save(*args, **kwargs)

        # New employee: assign the next ID, retrying if two requests collide
        for _ in range(5):
            self.employee_id = self.generate_employee_id()
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError:
                if not type(self).objects.filter(employee_id=self.employee_id).exists():
                    self.employee_id = ""
                    raise  # a different constraint failed, not the ID
        self.employee_id = ""
        raise IntegrityError("Could not generate a unique employee ID.")

    # ---------------------------------------------------------- validation
    def clean(self):
        super().clean()
        errors = {}

        if self.date_of_joining and self.date_of_exit and self.date_of_exit < self.date_of_joining:
            errors["date_of_exit"] = "Exit date cannot be before the joining date."
        elif self.status in self.EXIT_STATUSES and not self.date_of_exit:
            errors["date_of_exit"] = "Exit date is required for inactive or terminated employees."

        if self.manager_id and self._creates_manager_loop():
            errors["manager"] = (
                "This would create a reporting loop (an employee cannot report "
                "to themselves or to one of their own reports)."
            )

        if errors:
            raise ValidationError(errors)

    def _creates_manager_loop(self):
        if not self.pk:
            return False
        seen = set()
        current = self.manager
        while current is not None and current.pk not in seen:
            if current.pk == self.pk:
                return True
            seen.add(current.pk)
            current = current.manager
        return False

    # ----------------------------------------------------------- helpers
    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def initials(self):
        return f"{self.first_name[:1]}{self.last_name[:1]}".upper()

    @property
    def is_active(self):
        return self.status in self.ACTIVE_STATUSES

    @property
    def age(self):
        today = timezone.localdate()
        dob = self.date_of_birth
        return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))

    @property
    def tenure(self):
        """Time with the company, e.g. '3y 4m' (stops counting at the exit date)."""
        today = timezone.localdate()
        end = self.date_of_exit if self.date_of_exit and self.date_of_exit < today else today
        start = self.date_of_joining
        months = (end.year - start.year) * 12 + end.month - start.month - (end.day < start.day)
        years, months = divmod(max(months, 0), 12)
        return f"{years}y {months}m"