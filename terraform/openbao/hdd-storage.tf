resource "vault_policy" "hdd_storage" {
  name   = "hdd-storage"
  policy = file("${path.module}/policies/hdd-storage.hcl")
}

resource "vault_kubernetes_auth_backend_role" "hdd_storage" {
  backend                          = vault_auth_backend.kubernetes.path
  role_name                        = "hdd-storage"
  bound_service_account_names      = ["mount-hdd"]
  bound_service_account_namespaces = ["hdd-storage"]
  audience                         = "vault"
  token_policies                   = [vault_policy.hdd_storage.name]
  token_no_default_policy          = true
  token_ttl                        = 120
  token_max_ttl                    = 120
}
