# HybridRAG public demo on Azure (Container Apps, Terraform)

Live: https://hybridrag-demo.purplefield-46118f34.germanywestcentral.azurecontainerapps.io

One Azure Container App runs the demo image (`Dockerfile.demo`): the API, its own Postgres
and the eight sample documents in one container, with `DEMO=true` (see `app/demo.py`).
Uploads are off, visitors pick one of three demo users, and a daily cap protects the LLM quota.

| Resource | Purpose |
|---|---|
| `azurerm_resource_group` | Holds everything; deleting it deletes the demo |
| `azurerm_container_app_environment` | Consumption plan, no Log Analytics workspace (logs there cost money) |
| `azurerm_container_app` | 1 vCPU, 2 GiB, 0 to 1 replicas: it sleeps when unused. The LLM key is a Container Apps secret |
| `azurerm_consumption_budget_subscription` | Emails at 50, 80 and 100% of a monthly budget (default 10) |

## Cost

Container Apps gives every subscription 180,000 vCPU-seconds, 360,000 GiB-seconds and
2 million requests a month for free. At 1 vCPU and 2 GiB that is about 50 hours of active use
a month; a sleeping app costs nothing. There is no database, registry or log service to pay
for: the image lives on GitHub's container registry.

## Deploy

The image is built, started and checked by `.github/workflows/demo-image.yml` on every push
to main, then published as `ghcr.io/nithya-prakash/hybridrag-demo:<commit>`.

```bash
az login
export ARM_SUBSCRIPTION_ID=$(az account show --query id -o tsv)
export TF_VAR_llm_api_key=...   # from the environment, never a file
cd infra/azure
terraform init
terraform apply -var image=ghcr.io/nithya-prakash/hybridrag-demo:<commit> \
  -var budget_alert_email=you@example.com
```

The state file holds the LLM key, so it stays on the machine that applied it (`.gitignore`).
Follow the console with `az containerapp logs show -n hybridrag-demo -g rg-hybridrag-demo --follow`.

## Delete everything

```bash
terraform -chdir=infra/azure destroy
```

## Limits

- The first request after a quiet spell wakes the app: starting Postgres, loading two models
  and indexing the documents took 26 seconds in one measurement. After that, pages load at once
  and an answer takes about 2 seconds.
- The demo sign-in is a picker: anyone can choose any user. It shows the row-level security,
  not real authentication (that is `AUTH=supabase`).
- The daily cap and the per-visitor limit live in the process: a restart resets them, and the
  per-visitor limit trusts `X-Forwarded-For`, which a visitor can fake. Faking it does not get
  around the daily cap, since there is at most one replica.
