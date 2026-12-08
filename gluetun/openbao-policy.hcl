# Only the Gluetun configuration; no list, write or access to other secrets.
path "kv/data/gluetun" {
  capabilities = ["read"]
}
