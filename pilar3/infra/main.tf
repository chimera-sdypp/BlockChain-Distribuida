# ---------------------------------------------------------------- Red
resource "google_compute_network" "vpc" {
  name                    = "blockchain"
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "nodos" {
  name          = "blockchain-nodos"
  network       = google_compute_network.vpc.id
  region        = var.region
  ip_cidr_range = "10.10.0.0/20"

  secondary_ip_range {
    range_name    = "pods"
    ip_cidr_range = "10.20.0.0/16"
  }
  secondary_ip_range {
    range_name    = "servicios"
    ip_cidr_range = "10.30.0.0/20"
  }
}

# ---------------------------------------------------------------- Cluster
resource "google_container_cluster" "blockchain" {
  name     = "blockchain"
  location = var.zona

  network    = google_compute_network.vpc.id
  subnetwork = google_compute_subnetwork.nodos.id
  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "servicios"
  }

  # Los nodegroups van aparte: se borra el pool por defecto apenas se crea el cluster.
  remove_default_node_pool = true
  initial_node_count       = 1
  # La cuenta de los nodos también en el pool por defecto: sin esto usa la de Compute Engine por defecto,
  # y ci-github sólo puede usar gke-nodos (BC-110). Sólo cuenta al crear el cluster (ignore_changes de abajo).
  node_config {
    disk_type       = "pd-standard"
    disk_size_gb    = var.disco_gb
    service_account = data.google_service_account.nodos.email
  }

  # Los pods del escalador entran a GCP con la cuenta de servicio de abajo, sin claves.
  workload_identity_config {
    workload_pool = "${var.proyecto}.svc.id.goog"
  }

  release_channel {
    channel = "REGULAR"
  }

  # El Ingress lo atiende Traefik (Pipeline 2): sin esto, GKE además crearía su balanceador HTTP (pago).
  # Habilita el addon de NetworkPolicy (Calico) para aplicar las políticas de BC-104 sin recrear el cluster.
  addons_config {
    http_load_balancing {
      disabled = true
    }
    network_policy_config {
      disabled = false
    }
  }

  # Calico en vez de Dataplane V2 para no forzar la recreación del cluster existente (BC-104).
  network_policy {
    enabled  = true
    provider = "CALICO"
  }

  # Que un tofu destroy lo pueda borrar al terminar la evaluación.
  deletion_protection = false

  # node_config es el del pool por defecto, que se borra al crearlo: después el provider lee el de
  # un nodegroup (spot) y, sin esto, cada plan querría recrear el cluster.
  lifecycle {
    ignore_changes = [node_config]
  }
}

# Cuenta de los nodos: logs, métricas y bajar imágenes del Artifact Registry. La crea bootstrap/ con sus
# roles (BC-110): este módulo no crea cuentas ni da roles en el proyecto.
data "google_service_account" "nodos" {
  account_id = "gke-nodos"
}

# Antes las creaba este módulo: se olvidan del state sin borrarlas (ahora las maneja bootstrap/).
removed {
  from = google_service_account.nodos
  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_member.nodos
  lifecycle {
    destroy = false
  }
}

locals {
  nodegroups = {
    # Con taint: sólo entran los pods que lo toleran (RabbitMQ, Redis, Traefik, KEDA, observabilidad).
    infra = { min = var.nodos_infra, max = var.nodos_infra_max, taint = true }
    apps  = { min = var.nodos_apps, max = var.nodos_apps_max, taint = false }
  }
}

resource "google_container_node_pool" "nodegroup" {
  for_each           = local.nodegroups
  name               = each.key
  cluster            = google_container_cluster.blockchain.id
  initial_node_count = each.value.min

  autoscaling {
    min_node_count = each.value.min
    max_node_count = each.value.max
  }

  node_config {
    machine_type    = var.maquina
    spot            = var.spot
    disk_type       = "pd-standard"
    disk_size_gb    = var.disco_gb
    service_account = data.google_service_account.nodos.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    labels          = { nodegroup = each.key }

    dynamic "taint" {
      for_each = each.value.taint ? [1] : []
      content {
        key    = "nodegroup"
        value  = each.key
        effect = "NO_SCHEDULE"
      }
    }

    workload_metadata_config {
      mode = "GKE_METADATA"
    }
  }

  management {
    auto_repair  = true
    auto_upgrade = true
  }

  lifecycle {
    ignore_changes = [initial_node_count]
  }
}

# ---------------------------------------------------------------- Escalador (BC-29)
# Su ServiceAccount de Kubernetes (blockchain/escalador) actúa como esta cuenta de GCP. La cuenta y sus
# permisos sobre las VMs los crea bootstrap/ (BC-111); acá sólo va el binding de Workload Identity,
# que necesita el pool del cluster.
data "google_service_account" "escalador" {
  account_id = "escalador"
}

# Antes la creaba este módulo: se olvida del state sin borrarla (ahora la maneja bootstrap/).
removed {
  from = google_service_account.escalador
  lifecycle {
    destroy = false
  }
}

resource "google_service_account_iam_member" "escalador_desde_gke" {
  service_account_id = data.google_service_account.escalador.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.proyecto}.svc.id.goog[${var.namespace}/escalador]"
  depends_on         = [google_container_cluster.blockchain]
}
