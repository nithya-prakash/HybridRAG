# n8n workflow: document intake

`document_intake.json`: import it in n8n under Workflows → Import from file.

`POST /webhook/rag-ingest {"file_url": "https://…/handbook.pdf"}` downloads the file,
uploads it to `POST /documents` and answers with the API's status code and body
(`201` with the document id and chunk count, or the API's error).

Set `RAG_API_URL` on the n8n instance, and `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`
(n8n blocks `$env` in nodes by default).

Status: an earlier version, which also logged in and polled a background job, ran end to
end on 2026-10-08 in n8n 2.42.5. This shorter version for the current API (no login,
indexing finishes inside the upload request) has not been run in n8n yet.
