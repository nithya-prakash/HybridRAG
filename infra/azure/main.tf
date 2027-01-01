# The public HybridRAG demo on Azure Container Apps (Consumption plan). One container runs
# the API and its own Postgres (Dockerfile.demo). It scales to zero when nobody uses it, so
# a quiet month stays inside the free monthly grant. No Log Analytics workspace: logs cost
# money there; `az containerapp logs show --follow` still streams the console.

resource "azurerm_resource_group" "demo" {
  name     = "rg-hybridrag-demo"
  location = var.location
  tags     = { project = "hybridrag", managed_by = "terraform" }
}

resource "azurerm_container_app_environment" "demo" {
  name                = "cae-hybridrag-demo"
  location            = azurerm_resource_group.demo.location
  resource_group_name = azurerm_resource_group.demo.name
  tags                = azurerm_resource_group.demo.tags

  lifecycle {
    # Azure adds a free "Consumption" workload profile on creation; without this every
    # later apply would try to remove it.
    ignore_changes = [workload_profile]
  }
}

resource "azurerm_container_app" "demo" {
  name                         = "hybridrag-demo"
  container_app_environment_id = azurerm_container_app_environment.demo.id
  resource_group_name          = azurerm_resource_group.demo.name
  revision_mode                = "Single"
  tags                         = azurerm_resource_group.demo.tags

  secret {
    name  = "llm-api-key"
    value = var.llm_api_key
  }

  ingress {
    external_enabled = true
    target_port      = 8000
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 0 # sleeps when unused; the first request wakes it
    max_replicas = 1 # one process, so the daily question cap holds

    http_scale_rule {
      name                = "http"
      concurrent_requests = "20"
    }

    container {
      name   = "api"
      image  = var.image
      cpu    = 1
      memory = "2Gi"

      env {
        name  = "LLM_BASE_URL"
        value = var.llm_base_url
      }
      env {
        name  = "LLM_MODEL"
        value = var.llm_model
      }
      env {
        name        = "LLM_API_KEY"
        secret_name = "llm-api-key"
      }
      env {
        name  = "DEMO_DAILY_QUESTIONS"
        value = tostring(var.daily_questions)
      }

      # Starting Postgres, loading two models and indexing the documents takes a while.
      startup_probe {
        transport               = "HTTP"
        port                    = 8000
        path                    = "/health"
        initial_delay           = 10
        interval_seconds        = 10
        failure_count_threshold = 10
      }
      liveness_probe {
        transport = "HTTP"
        port      = 8000
        path      = "/health"
      }
    }
  }

  lifecycle {
    ignore_changes = [workload_profile_name] # the profile Azure added, see the environment
  }
}

data "azurerm_subscription" "current" {}

resource "azurerm_consumption_budget_subscription" "monthly" {
  name            = "budget-hybridrag-demo"
  subscription_id = data.azurerm_subscription.current.id
  amount          = var.budget_amount
  time_grain      = "Monthly"

  time_period {
    start_date = formatdate("YYYY-MM-01'T'00:00:00Z", plantimestamp())
  }

  dynamic "notification" {
    for_each = [50, 80, 100]
    content {
      enabled        = true
      threshold      = notification.value
      operator       = "GreaterThanOrEqualTo"
      threshold_type = "Actual"
      contact_emails = [var.budget_alert_email]
    }
  }

  lifecycle {
    ignore_changes = [time_period] # the start date only matters when the budget is created
  }
}
