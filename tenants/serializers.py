from django.contrib.auth.models import User
from rest_framework import serializers

from .models import Tenant, TenantMembership


class TenantCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tenant
        fields = ["id", "name", "slug"]
        read_only_fields = ["id"]


class TenantMemberCreateSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    role = serializers.ChoiceField(
        choices=TenantMembership.Role.choices,
        default=TenantMembership.Role.DEVELOPER,
    )

    def validate_username(self, value):
        try:
            return User.objects.get(username=value)
        except User.DoesNotExist as error:
            raise serializers.ValidationError(
                "No user exists with this username."
            ) from error
