# HybridRAG on AWS (one EC2 instance, Terraform)

One EC2 instance runs `docker compose up` from this repo. Secrets live in one SSM Parameter
Store value; the instance reads it through its IAM role, so there are no access keys anywhere.

| Resource | Purpose |
|---|---|
| `aws_instance` (Amazon Linux 2023, IMDSv2 only, encrypted gp3) | Runs Postgres, Qdrant and the API |
| `aws_iam_role` / instance profile | Read that one SSM parameter; SSM Session Manager instead of SSH |
| `aws_security_group` | Port 8000 from `allowed_cidrs` only; no SSH |
| `aws_eip` | Stable public address |
| `aws_budgets_budget` | Email alert at 80% of the monthly budget |

## Deploy

1. Write the env file and store it in SSM. Use a hosted LLM, since the instance runs no Ollama:
   ```bash
   printf 'LLM_BASE_URL=https://api.groq.com/openai/v1\nLLM_API_KEY=...\nLLM_MODEL=openai/gpt-oss-120b\n' > prod.env
   aws ssm put-parameter --name /hybridrag/prod/env --type SecureString \
     --value file://prod.env --region eu-central-1
   rm prod.env
   ```
2. Plan and apply. Read the plan first: it should only create resources.
   ```bash
   terraform init
   terraform apply -var budget_alert_email=you@example.com -var 'allowed_cidrs=["YOUR.IP/32"]'
   ```
3. First boot takes about 10 minutes (Docker install, image build, model download). Follow it with
   `aws ssm start-session --target <instance-id>` and `sudo tail -f /var/log/hybridrag-bootstrap.log`.
   After changing the SSM value, run `sudo hybridrag-redeploy` in a session.
4. Check `curl http://<public_ip>:8000/health`, then `terraform destroy` when done.

## Status

Never applied. CI checks it with `terraform fmt -check` and `terraform validate`, which catch
syntax and reference errors but not AWS-side problems. The API has no login, so do not open
port 8000 beyond your own IP.
