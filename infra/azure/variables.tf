variable "location" {
  description = "Azure region. Azure for Students allows only some regions: check yours first."
  type        = string
  default     = "germanywestcentral"
}

variable "image" {
  description = "Demo image built by .github/workflows/demo-image.yml, pinned to a commit tag."
  type        = string
}

variable "llm_base_url" {
  description = "Any OpenAI-compatible endpoint."
  type        = string
  default     = "https://api.groq.com/openai/v1"
}

variable "llm_model" {
  type    = string
  default = "openai/gpt-oss-120b"
}

variable "llm_api_key" {
  description = "Stored as a Container Apps secret. Pass it as TF_VAR_llm_api_key, never in a file."
  type        = string
  sensitive   = true
}

variable "daily_questions" {
  description = "Questions per day for all visitors together (the LLM's free tier is limited)."
  type        = number
  default     = 60
}

variable "budget_amount" {
  description = "Monthly budget in the subscription's currency; alerts at 50, 80 and 100 percent."
  type        = number
  default     = 10
}

variable "budget_alert_email" {
  type = string
}
