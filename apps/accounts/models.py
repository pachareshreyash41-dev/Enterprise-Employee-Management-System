from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as DjangoUserManager
from django.core.validators import RegexValidator
from django.db import models

from apps.core.models import Role, TimeStampedModel


class UserManager(DjangoUserManager):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        # `createsuperuser` gets the Administrator role automatically
        extra_fields.setdefault("role", Role.ADMIN)
        return super().create_superuser(username, email, password, **extra_fields)


class User(TimeStampedModel, AbstractUser):
    email = models.EmailField("email address", unique=True)
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.EMPLOYEE,
        db_index=True,
    )
    phone = models.CharField(
        max_length=16,
        blank=True,
        validators=[
            RegexValidator(
                r"^\+?\d{10,15}$",
                "Enter a valid phone number (10-15 digits, optional leading +).",
            )
        ],
    )

    objects = UserManager()

    class Meta:
        ordering = ["username"]
        verbose_name = "user"
        verbose_name_plural = "users"

    def __str__(self):
        return self.get_full_name() or self.username

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    # Role helpers. Each one includes the roles above it.
    @property
    def is_admin(self):
        return self.is_superuser or self.role == Role.ADMIN

    @property
    def is_hr(self):
        """HR or Admin."""
        return self.is_admin or self.role == Role.HR

    @property
    def is_manager(self):
        """Manager, HR or Admin."""
        return self.is_hr or self.role == Role.MANAGER