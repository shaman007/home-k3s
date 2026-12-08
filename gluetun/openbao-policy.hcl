# Only the Gluetun configuration; no list, write or access to other secrets.
path "kv/data/gluetun" {
  capabilities = ["read"]
}

# External Secrets validates its own token before reading provider data.
path "auth/token/lookup-self" {
  capabilities = ["read"]
}
