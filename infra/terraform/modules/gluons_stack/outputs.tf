output "database_instance" { value = module.database.connection_name }
output "database_instance_name" { value = module.database.instance_name }
output "database_private_ip" { value = module.database.private_ip }
output "image_repository" { value = module.storage.image_repository }
output "kms_key" { value = module.security.kms_key_id }
output "media_kms_key_name" { value = module.security.media_kms_key_name }
output "secret_ids" { value = module.security.secret_ids }
output "service_accounts" { value = module.identities.emails }
output "backend_urls" { value = module.services.backend_urls }
output "runtime_env" { value = local.runtime_env }
output "web_service" { value = module.services.web_url }
output "public_origins" {
  value = { api = local.api_url, web = local.web_url }
}
output "edge_ip_address" {
  value = local.load_balancer_on ? module.edge[0].ip_address : null
}
output "media_staging_bucket" { value = module.storage.media_staging_bucket }
output "media_staging_encrypted" { value = module.storage.media_staging_encrypted }
output "egress_static_ip" { value = module.network.egress_static_ip }
output "egress_static_ip_name" { value = module.network.egress_static_ip_name }
output "queue_ids" { value = module.messaging.queue_ids }
output "topic_ids" { value = module.messaging.topic_ids }
output "webhook_subscription_names" { value = module.messaging.webhook_subscription_names }
output "webhook_dead_letter_max_attempts" { value = module.messaging.webhook_dead_letter_max_attempts }
output "mounted_secret_env" { value = module.security.mounted_env }
output "workload_identity_provider" {
  value = var.github_repository != "" ? module.ci_identity[0].provider_name : null
}
