import json
from pathlib import Path

WORKFLOW = Path(__file__).parents[1] / "automation" / "n8n" / "document_intake.json"


def test_workflow_uploads_to_the_documents_endpoint_and_is_connected():
    workflow = json.loads(WORKFLOW.read_text())
    nodes = {node["name"]: node for node in workflow["nodes"]}
    assert nodes["Upload document"]["parameters"]["url"].endswith("/documents")
    targets = {c[0][0]["node"] for c in (v["main"] for v in workflow["connections"].values())}
    assert targets == set(nodes) - {"Webhook"}
