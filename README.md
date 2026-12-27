# Multi-tenant model platform

This Django/DRF service provides tenant membership, tenant-scoped model
registry APIs, model versioning, and private model artifact uploads to MinIO.
KServe deployment is not wired into the application yet.

## Authentication

Obtain a DRF API token with an existing Django user:

```http
POST /api/auth/token/
Content-Type: application/json

{"username": "alice", "password": "..."}
```

Send the returned token on subsequent calls:

```http
Authorization: Token <token>
```

Tokens are currently non-expiring DRF tokens. This is suitable only as an MVP
authentication mechanism; add rotation/expiry or use an OIDC provider before
production.

## Tenants and roles

- `GET /api/tenants/` lists the authenticated user's tenants.
- `POST /api/tenants/` creates a tenant and makes its creator an `OWNER`.
- `GET|POST /api/tenants/<slug>/members/` lists/adds existing Django users.
- `PATCH|DELETE /api/tenants/<slug>/members/<membership-id>/` changes/removes a
  membership. The last owner cannot be removed or demoted.

Roles:

- `OWNER`: full tenant and member administration.
- `ADMIN`: member management, but cannot grant or change owner/admin roles.
- `DEVELOPER`: create/update models and versions, and upload artifacts.
- `VIEWER`: read-only access.
- `MEMBER`: legacy role retained for existing memberships; treated like
  `DEVELOPER`.

## Tenant-scoped registry APIs

All model, model-version, and artifact API requests require an explicit tenant:

```http
X-Tenant-Slug: acme
```

The service verifies that the authenticated user belongs to that tenant and
scopes resource lookup to it. A resource belonging to another tenant is not
retrievable through the selected tenant.

Current registry routes include `/api/models/`, `/api/model-versions/`,
`/api/artifacts/`, and `/api/model-versions/<id>/upload-artifact/`.

## MinIO artifact storage

The configured bucket defaults to `inferhub-artifact`. For local development,
copy `.env.example` to `.env` and replace the MinIO credentials with your own:

```bash
cp .env.example .env
```

Django loads `.env` automatically from the project root. Variables already set
in the shell or runtime environment take precedence. The real `.env` file is
git-ignored; never commit it. The application reads these values:

- `MINIO_BUCKET_NAME` (optional; defaults to `inferhub-artifact`)
- `MINIO_ENDPOINT_URL` (optional; defaults to `http://127.0.0.1:9000`)
- `MINIO_ACCESS_KEY`
- `MINIO_SECRET_KEY`
- `MINIO_REGION_NAME` (optional; defaults to `us-east-1`)

When Django runs on the host and MinIO runs in Minikube, forward MinIO's S3 API
port to the host:

```bash
kubectl port-forward -n default svc/minio-service 9000:9000
```

Configure the access key and secret for a MinIO user that has access only to
the model-artifact bucket. Do not commit credentials. The MinIO console uses a
different port; Django must be configured with the S3 API endpoint.

Objects are stored under tenant-, model-, and version-specific prefixes, for
example:

```text
s3://inferhub-artifact/tenants/acme-1/models/iris-2/versions/v1-7/artifacts/<upload-id>/model.joblib
```

The actual prefix includes database IDs as well as readable slugs to keep
same-named tenants/models distinct. `.onnx` files are stored directly. A
`.tar.gz` upload is safely unpacked into that version's object prefix; absolute
paths, parent-directory traversal, links, duplicate paths, and archives over
the configured file/expanded-size limits are rejected. The API returns the
version's `s3://` prefix as `storage_uri`. A later KServe integration can use
that prefix as the model storage URI, once the tenant namespace has access to
the matching MinIO credentials.

Uploads use the existing authenticated route:

```bash
curl -X POST \
  -H 'Authorization: Token <api-token>' \
  -H 'X-Tenant-Slug: acme' \
  -F 'file=@./model.tar.gz' \
  http://127.0.0.1:8000/api/model-versions/<version-id>/upload-artifact/
```

Use the MinIO S3 API port-forward in a separate terminal while Django is running:

```bash
kubectl port-forward -n default svc/minio-service 9000:9000
```

## Next integration stage

The target deployment design is one Kubernetes namespace per tenant, KServe
`InferenceService` resources in that namespace, and tenant/version-specific
MinIO object prefixes. The application still needs an explicitly scoped
Kubernetes service account/RBAC policy, MinIO bucket configuration reachable
from both the Django process and cluster pods, and a model-format/runtime
contract before deployment endpoints can be enabled.
