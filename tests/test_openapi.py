import yaml
from django.core.management import call_command


def test_schema_generates_without_errors_or_warnings(tmp_path):
    out = tmp_path / "schema.yml"
    # --fail-on-warn makes any error or warning raise
    call_command("spectacular", "--validate", "--fail-on-warn", "--file", str(out))
    schema = yaml.safe_load(out.read_text())
    paths = schema["paths"]
    assert "/api/public/events/{event_id}/holds/" in paths
    assert "/api/public/holds/{token}/checkout/" in paths
    assert "/api/payments/webhooks/psp/" in paths


def test_schema_and_docs_routes(client):
    r = client.get("/api/schema/")
    assert r.status_code == 200
    assert client.get("/api/docs/").status_code == 200
