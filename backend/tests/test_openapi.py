"""Contrato OpenAPI (F1-08A): servido en /api/schema/ y versionado sin drift."""

from pathlib import Path

import yaml
from django.core.management import call_command
from django.test import Client

COMMITTED = Path(__file__).resolve().parents[1] / "openapi" / "schema.yaml"


def generate(path: Path) -> str:
    call_command("spectacular", "--validate", "--fail-on-warn", "--file", str(path))
    return path.read_text()


def test_committed_schema_matches_the_generated_one_deterministically(tmp_path: Path) -> None:
    first, second = generate(tmp_path / "a.yaml"), generate(tmp_path / "b.yaml")
    assert first == second  # determinista
    assert first == COMMITTED.read_text(), "Regenerar: ver backend/README.md (Contrato OpenAPI)"


def test_schema_endpoint_serves_the_contract_without_internal_routes() -> None:
    response = Client().get("/api/schema/")
    assert response.status_code == 200
    schema = yaml.safe_load(response.content)
    assert schema["info"]["title"] == "Good Doggy CRM API"
    # Solo el contrato: ni health, ni el propio schema.
    assert schema["openapi"].startswith("3.") and set(schema["paths"]) == {
        "/api/v1/auth/csrf/",
        "/api/v1/auth/login/",
        "/api/v1/auth/login/mfa/",
        "/api/v1/auth/password-reset/",
        "/api/v1/auth/password-reset/confirm/",
        "/api/v1/auth/logout/",
        "/api/v1/auth/mfa/",
        "/api/v1/auth/mfa/backup-codes/",
        "/api/v1/auth/mfa/disable/",
        "/api/v1/auth/mfa/step-up/",
        "/api/v1/auth/mfa/totp/",
        "/api/v1/auth/mfa/totp/confirm/",
        "/api/v1/auth/session/",
        "/api/v1/auth/test-accounts/",
        "/api/v1/invitations/preview/",  # F2-130a
        "/api/v1/invitations/accept/",  # F2-130b
        "/api/v1/me/organizations/",
        "/api/v1/o/{org_slug}/audit/",
        "/api/v1/o/{org_slug}/brands/",
        "/api/v1/o/{org_slug}/brands/{brand_id}/",
        "/api/v1/o/{org_slug}/categories/",
        "/api/v1/o/{org_slug}/categories/{category_id}/",
        "/api/v1/o/{org_slug}/lost-reasons/",  # F5-02
        "/api/v1/o/{org_slug}/lost-reasons/{lost_reason_id}/",  # F5-02c
        "/api/v1/o/{org_slug}/opportunities/",  # F5-04b
        "/api/v1/o/{org_slug}/opportunities/{opportunity_id}/",  # F5-04c
        "/api/v1/o/{org_slug}/opportunities/{opportunity_id}/assign/",  # F5-04f
        "/api/v1/o/{org_slug}/opportunities/{opportunity_id}/move/",  # F5-04g
        "/api/v1/o/{org_slug}/opportunities/{opportunity_id}/reopen/",
        "/api/v1/o/{org_slug}/opportunities/{opportunity_id}/win/",  # F5-04h
        "/api/v1/o/{org_slug}/opportunities/{opportunity_id}/lose/",
        "/api/v1/o/{org_slug}/conversations/",  # F6-02
        "/api/v1/o/{org_slug}/conversations/unanswered/",  # F6-09
        "/api/v1/o/{org_slug}/conversations/accounts/",  # UX-INBOX-02d
        "/api/v1/o/{org_slug}/conversations/media-views/",  # MEDIA-12
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/",
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/messages/",
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/notes/",  # F6-05a2
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/messaging-policy/",  # F7-05a
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/attachments/{attachment_id}/url/",
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/messages/{message_id}/file/url/",
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/media/",  # F7-09b2
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/assign/",
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/human-request/",  # F8-08n
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/ai-exclusion/",  # F8-13
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/quick-replies/",  # F6-08a2
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/quick-replies/{quick_reply_id}/render/",
        "/api/v1/o/{org_slug}/quick-replies/",  # F6-08a3
        "/api/v1/o/{org_slug}/quick-replies/{quick_reply_id}/",
        "/api/v1/o/{org_slug}/quick-reply-categories/",  # F6-08a4
        "/api/v1/o/{org_slug}/quick-reply-categories/{category_id}/",
        "/api/v1/o/{org_slug}/ai/budget/",  # F8-05b3
        "/api/v1/o/{org_slug}/ai/switch/",  # F8-06
        "/api/v1/o/{org_slug}/ai/switch/off/",
        "/api/v1/o/{org_slug}/ai/switch/on/",
        "/api/v1/o/{org_slug}/ai/handoff-reply/",  # F8-08l
        "/api/v1/o/{org_slug}/ai/provider-accounts/",  # F8-03c
        "/api/v1/o/{org_slug}/ai/provider-accounts/{account_id}/",
        "/api/v1/o/{org_slug}/ai/provider-accounts/{account_id}/key/",
        "/api/v1/o/{org_slug}/ai/provider-accounts/{account_id}/test/",  # F8-03d
        "/api/v1/o/{org_slug}/ai/provider-accounts/{account_id}/model/",  # F8-05b6
        "/api/v1/o/{org_slug}/automations/",  # F11-07
        "/api/v1/o/{org_slug}/automations/rules/{key}/",
        "/api/v1/o/{org_slug}/automations/pause/",
        "/api/v1/o/{org_slug}/automations/resume/",
        "/api/v1/o/{org_slug}/automations/runs/",  # F11-07b
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/copilot/suggest/",  # F8-08h
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/copilot/summary/",  # F8-08i
        "/api/v1/o/{org_slug}/conversations/{conversation_id}/copilot/suggestions/"
        "{suggestion_id}/insert/",  # F8-08j
        "/api/v1/o/{org_slug}/channels/",  # F7-07a
        "/api/v1/o/{org_slug}/channels/{account_id}/",
        "/api/v1/o/{org_slug}/channels/sandbox/inbound/",
        "/api/v1/o/{org_slug}/channels/whatsapp/",
        "/api/v1/o/{org_slug}/channels/whatsapp/embedded-signup/",
        "/api/v1/o/{org_slug}/channels/whatsapp/embedded-signup/start/",
        "/api/v1/o/{org_slug}/channels/whatsapp/{account_id}/",
        "/api/v1/o/{org_slug}/channels/whatsapp/{account_id}/token/",
        "/api/v1/o/{org_slug}/channels/{platform}/",
        "/api/v1/o/{org_slug}/channels/{platform}/{account_id}/",
        "/api/v1/o/{org_slug}/channels/{platform}/{account_id}/token/",
        "/api/v1/o/{org_slug}/quotes/",  # F5-09d
        "/api/v1/o/{org_slug}/quotes/{quote_id}/",  # F5-09d2
        "/api/v1/o/{org_slug}/quotes/{quote_id}/items/{line_id}/price/",  # F5-09e2
        "/api/v1/o/{org_slug}/quotes/{quote_id}/items/{line_id}/discount/",  # F5-09e2b
        "/api/v1/o/{org_slug}/quotes/{quote_id}/request-approval/",
        "/api/v1/o/{org_slug}/quotes/{quote_id}/approve/",  # F5-09e3
        "/api/v1/o/{org_slug}/quotes/{quote_id}/reject/",
        "/api/v1/o/{org_slug}/quotes/{quote_id}/withdraw-request/",
        "/api/v1/o/{org_slug}/quotes/{quote_id}/cancel/",
        "/api/v1/o/{org_slug}/quotes/{quote_id}/issue/",  # F5-09e4
        "/api/v1/o/{org_slug}/quotes/{quote_id}/accept/",  # F5-09e5
        "/api/v1/o/{org_slug}/quotes/{quote_id}/decline/",
        "/api/v1/o/{org_slug}/quotes/{quote_id}/revise/",
        "/api/v1/o/{org_slug}/quotes/discount-policies/",  # F5-09b5
        "/api/v1/o/{org_slug}/tasks/",  # F5-08b
        "/api/v1/o/{org_slug}/tasks/{task_id}/",
        "/api/v1/o/{org_slug}/tasks/{task_id}/assign/",  # F5-08b3
        "/api/v1/o/{org_slug}/tasks/{task_id}/complete/",
        "/api/v1/o/{org_slug}/tasks/{task_id}/cancel/",
        "/api/v1/o/{org_slug}/tasks/{task_id}/reopen/",
        "/api/v1/o/{org_slug}/pipelines/",
        "/api/v1/o/{org_slug}/pipelines/{pipeline_id}/",  # F5-02d
        "/api/v1/o/{org_slug}/pipelines/{pipeline_id}/stages/",  # F5-02e
        "/api/v1/o/{org_slug}/pipelines/{pipeline_id}/stages/order/",
        "/api/v1/o/{org_slug}/pipelines/{pipeline_id}/stages/{stage_id}/",
        "/api/v1/o/{org_slug}/contacts/",  # F4-02
        "/api/v1/o/{org_slug}/contacts/{contact_id}/",
        "/api/v1/o/{org_slug}/contacts/{contact_id}/assignment/",  # F4-08
        "/api/v1/o/{org_slug}/contacts/{contact_id}/notes/",
        "/api/v1/o/{org_slug}/contacts/{contact_id}/notes/{note_id}/",
        "/api/v1/o/{org_slug}/contacts/{contact_id}/tags/{tag_id}/",  # F4-11b
        "/api/v1/o/{org_slug}/tags/",  # F4-11
        "/api/v1/o/{org_slug}/tags/{tag_id}/",
        "/api/v1/o/{org_slug}/products/",
        "/api/v1/o/{org_slug}/products/{product_id}/",
        "/api/v1/o/{org_slug}/products/{product_id}/variants/",
        "/api/v1/o/{org_slug}/products/{product_id}/variants/{variant_id}/",
        "/api/v1/o/{org_slug}/variants/",  # F3-48i
        "/api/v1/o/{org_slug}/branches/",
        "/api/v1/o/{org_slug}/branches/{branch_id}/",
        "/api/v1/o/{org_slug}/inventory/imports/",  # F3-20b
        "/api/v1/o/{org_slug}/inventory/imports/template/",
        "/api/v1/o/{org_slug}/inventory/imports/{import_id}/apply/",  # F3-21
        "/api/v1/o/{org_slug}/inventory/imports/{import_id}/errors/",
        "/api/v1/o/{org_slug}/inventory/imports/{import_id}/rows/",
        "/api/v1/o/{org_slug}/inventory/imports/{import_id}/revert/",  # F3-24
        "/api/v1/o/{org_slug}/inventory/levels/",
        "/api/v1/o/{org_slug}/inventory/movements/",
        "/api/v1/o/{org_slug}/inventory/reservations/",
        "/api/v1/o/{org_slug}/inventory/reservations/{reservation_id}/release/",
        "/api/v1/o/{org_slug}/inventory/transfers/",  # F3-31
        "/api/v1/o/{org_slug}/invitations/",
        "/api/v1/o/{org_slug}/invitations/{invitation_id}/status/",
        "/api/v1/o/{org_slug}/invitations/{invitation_id}/resend/",
        "/api/v1/o/{org_slug}/me/",
        "/api/v1/o/{org_slug}/members/",
        "/api/v1/o/{org_slug}/members/{membership_id}/roles/{role_id}/",
        "/api/v1/o/{org_slug}/members/{membership_id}/branch/",
        "/api/v1/o/{org_slug}/members/{membership_id}/status/",
        "/api/v1/o/{org_slug}/organization/",  # F11-11
        "/api/v1/o/{org_slug}/permissions/",
        "/api/v1/o/{org_slug}/pricing/price-lists/",  # F3-40b
        "/api/v1/o/{org_slug}/pricing/price-lists/{price_list_id}/",
        "/api/v1/o/{org_slug}/pricing/price-lists/{price_list_id}/prices/",  # F3-44
        "/api/v1/o/{org_slug}/pricing/price-lists/{price_list_id}/margins/",  # F3-46d
        "/api/v1/o/{org_slug}/pricing/price-lists/{price_list_id}/ai-exposable/",  # F8-07b
        "/api/v1/o/{org_slug}/pricing/variants/{variant_id}/price-history/",  # F3-44b
        "/api/v1/o/{org_slug}/pricing/variants/{variant_id}/costs/",  # F3-46c
        "/api/v1/o/{org_slug}/pricing/promotions/",  # F3-48d
        "/api/v1/o/{org_slug}/pricing/promotions/{promotion_id}/",
        "/api/v1/o/{org_slug}/pricing/promotions/{promotion_id}/cancel/",  # F3-48e
        "/api/v1/o/{org_slug}/pricing/batches/",  # F3-49b
        "/api/v1/o/{org_slug}/pricing/batches/{batch_id}/",
        "/api/v1/o/{org_slug}/pricing/batches/{batch_id}/cancel/",  # F3-49c
        "/api/v1/o/{org_slug}/pricing/batches/{batch_id}/items/",
        "/api/v1/o/{org_slug}/pricing/promotions/{promotion_id}/publish/",
        "/api/v1/o/{org_slug}/roles/",
        "/api/v1/o/{org_slug}/roles/{role_id}/",
        "/api/v1/o/{org_slug}/roles/{role_id}/permissions/{code}/",
        "/api/v1/o/{org_slug}/teams/",
        "/api/v1/o/{org_slug}/teams/{team_id}/",
        "/api/v1/o/{org_slug}/teams/{team_id}/members/",
        "/api/v1/o/{org_slug}/teams/{team_id}/members/{membership_id}/",
        "/api/v1/o/{org_slug}/warehouses/",
        "/api/v1/o/{org_slug}/warehouses/{warehouse_id}/",
    }
    login = schema["paths"]["/api/v1/auth/login/"]["post"]
    assert login["operationId"] == "auth_login" and "security" not in login  # sin sesión previa
    error = {"$ref": "#/components/schemas/Error"}
    assert login["responses"]["401"]["content"]["application/json"]["schema"] == error
    assert schema["paths"]["/api/v1/auth/session/"]["get"]["security"] == [{"sessionCookie": []}]
    parts = schema["components"]["schemas"]
    assert set(parts["User"]["properties"]) == {"id", "email", "first_name", "last_name"}
    assert parts["LoginRequest"]["properties"]["password"]["writeOnly"] is True


def test_no_component_borrows_the_strict_mixin_text_and_the_stages_are_bounded() -> None:
    """F5-02f: la docstring de `Closed` (el `overide_value` de promociones) no describe los
    serializadores estrictos; `NewStageRequest` dice lo que pide; `stages` lleva sus topes."""
    text = COMMITTED.read_text()
    assert "overide_value" not in text and "todos opcionales" not in text
    parts = yaml.safe_load(text)["components"]["schemas"]
    for name in ("NewStageRequest", "AddStageRequest"):
        assert parts[name]["description"].startswith("Una etapa nueva: pide `name`, `code`")
        assert set(parts[name]["required"]) >= {
            "name", "code", "stage_type", "default_probability", "color",
        }  # fmt: skip
    for name in ("PipelineCreateRequest", "LostReasonCreateRequest", "StageOrderRequest"):
        assert "description" not in parts[name], name
    stages = parts["PipelineCreateRequest"]["properties"]["stages"]
    assert (stages["minItems"], stages["maxItems"]) == (1, 30)
    assert stages["items"] == {"$ref": "#/components/schemas/NewStageRequest"}
    order = parts["StageOrderRequest"]["properties"]["stage_ids"]
    assert (order["minItems"], order["maxItems"]) == (1, 30)
