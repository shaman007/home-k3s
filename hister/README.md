# Nogon (formerly Hister)

The application uses `asciimoo/nogon:v0.22.0` through the Harbor GitHub proxy
and the `NOGON_*` environment variables. Upstream source:
https://github.com/asciimoo/nogon/tree/v0.22.0

Keep the existing `hister` Kubernetes/Argo identities, PVC, OpenBao secret path,
metrics secret references and `https://hister.andreybondarenko.com/` endpoint.
The rename must reuse `/data` and `/data/config.yml`; it requires no namespace,
volume or credential migration. Historical audit snapshots retain their names.

The disposable functional probe is:

```sh
python3 tools/security/test_hister_readonly_root.py
```

It exercises the Nogon binary with a read-only root, UID/GID 65532, text/PDF
import and search, reindexing and persistence after restart. It needs working
rootless Podman user namespaces; unit tests alone do not prove these operations.
