from pathlib import PurePath

from django.conf import settings
from rest_framework import serializers

from tenants.permissions import get_tenant_membership

from .models import Model, ModelArtifact, ModelVersion


class ModelSerializer(serializers.ModelSerializer):
    class Meta:
        model = Model
        fields = ["id", "tenant", "name", "description", "created_at"]
        read_only_fields = ["id", "tenant", "created_at"]


class ModelArtifactSerializer(serializers.ModelSerializer):
    class Meta:
        model = ModelArtifact
        fields = [
            "id",
            "model_version",
            "storage_uri",
            "original_filename",
            "file_size",
            "sha256",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "storage_uri",
            "original_filename",
            "file_size",
            "sha256",
            "created_at",
        ]


class ModelArtifactUploadSerializer(serializers.Serializer):
    file = serializers.FileField()

    def validate_file(self, value):
        max_upload_size = getattr(
            settings,
            "MODEL_ARTIFACT_MAX_UPLOAD_SIZE",
            50 * 1024 * 1024,
        )
        if value.size > max_upload_size:
            raise serializers.ValidationError("File exceeds the configured upload size limit.")

        original_name = value.name or ""
        normalized_name = original_name.strip().replace("\\", "/")
        safe_name = PurePath(normalized_name).name
        if (
            not safe_name
            or safe_name in {".", ".."}
            or safe_name != normalized_name
            or any(ord(character) < 32 for character in safe_name)
        ):
            raise serializers.ValidationError("Unsafe or missing filename.")

        if not safe_name.lower().endswith((".onnx", ".tar.gz")):
            raise serializers.ValidationError(
                "Only .onnx and .tar.gz model artifacts are supported."
            )

        if value.size == 0:
            raise serializers.ValidationError("Uploaded file is empty.")

        return value

class ModelVersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ModelVersion
        fields = ["id", "model", "version"]
        read_only_fields = ["id"]

    def validate_model(self, model):
        membership = get_tenant_membership(self.context["request"])
        if model.tenant_id != membership.tenant_id:
            raise serializers.ValidationError(
                "The model is outside the selected tenant."
            )

        return model