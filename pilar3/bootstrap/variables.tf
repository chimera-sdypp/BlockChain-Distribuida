variable "proyecto" {
  description = "ID del proyecto de GCP (cuenta de prueba de USD 300)"
  type        = string
}

variable "region" {
  description = "Región del Artifact Registry (la misma del cluster)"
  type        = string
  default     = "us-central1"
}

variable "repositorio" {
  description = "Repo de GitHub que puede entrar por OIDC (dueño/nombre)"
  type        = string
  default     = "chimera-sdypp/BlockChain-Distribuida"
}

# Lo que hace la cuenta «ci» en los pipelines desde main: crear la red, el firewall, el cluster y la plantilla
# de las VMs (1 y 4), desplegar en GKE (2 y 3) y subir imágenes (3 y 4). El state lo escribe por el permiso del
# bucket. No crea cuentas ni da roles en el proyecto (BC-110): eso está en este módulo, que aplica el Owner.
# Usar las cuentas nodos y minero-cpu se le da sobre cada cuenta, no en el proyecto.
variable "roles_ci" {
  description = "Roles de la cuenta de servicio de los pipelines"
  type        = list(string)
  default = [
    "roles/compute.networkAdmin",
    "roles/compute.securityAdmin",
    "roles/compute.instanceAdmin.v1",
    "roles/container.admin",
    "roles/artifactregistry.writer",
  ]
}
