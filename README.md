# Multi-tenant model platform

This Django/DRF service currently provides tenant membership, tenant-scoped
model registry APIs, model versioning, and private model artifact uploads.
KServe deployment and MinIO-backed artifact storage are not wired into the
application yet.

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
`/api/artifacts/`, and
`/api/model-versions/<id>/upload-artifact/`. Artifact uploads are still stored
on the configured Django storage backend; MinIO and KServe integration remain
the next implementation stage.

## Next integration stage

The target deployment design is one Kubernetes namespace per tenant, KServe
`InferenceService` resources in that namespace, and tenant/version-specific
MinIO object prefixes. The application still needs an explicitly scoped
Kubernetes service account/RBAC policy, MinIO bucket configuration reachable
from both the Django process and cluster pods, and a model-format/runtime
contract before deployment endpoints can be enabled.
