from __future__ import annotations

import asyncio
import copy
import json

import pytest

from anteroom.services import option_lookup as lookup
from anteroom.services.native_field_fill import validated_values


def forms():
    labels = [f"Catalog brand {i}" for i in range(5000)] + ["Chase Authentics", "Fruit of the Loom"]
    return {"ebay": {"fields": [{"path": "ebay_specifics.brand", "options": labels,
                                "selection_only": True,
                                "option_values": {label: str(i) for i, label in enumerate(labels)}}]}}


def search(query="", offset=0, field="ebay_specifics.brand", marketplace="ebay"):
    return dict(marketplace=marketplace, field=field, query=query, offset=offset)


def test_searches_complete_catalog_fuzzily_and_returns_exact_ids():
    source = forms()
    before = copy.deepcopy(source)
    catalog = lookup.OptionCatalog(source)
    result = catalog.search(search("chase autentics"))
    assert result["results"][0] == {"label": "Chase Authentics", "value": "5000"}
    assert catalog.search(search("Fruit of the Loom"))["results"][0]["value"] == "5001"
    assert source == before
    # A snapshot's pages cannot change underneath a request.
    source["ebay"]["fields"][0]["options"].clear()
    assert catalog.search(search("Chase Authentics"))["results"][0]["value"] == "5000"


def test_can_browse_every_option_with_stable_pages():
    catalog = lookup.OptionCatalog(forms())
    offset, labels = 0, []
    while offset is not None:
        result = catalog.search(search(offset=offset))
        assert len(result["results"]) <= lookup.PAGE_SIZE
        labels += [item["label"] for item in result["results"]]
        offset = result["next_offset"]
    assert labels == forms()["ebay"]["fields"][0]["options"]


@pytest.mark.parametrize("args", [None, [], search(offset=-1), search(offset=True), search(query=3),
                                  search(query="x" * 201), search(field="secret"), search(marketplace="other")])
def test_rejects_invalid_requests_and_unknown_scopes(args):
    assert "error" in lookup.OptionCatalog(forms()).search(args)


def test_no_match_is_empty_and_constraints_are_preserved():
    source = forms()
    row = source["ebay"]["fields"][0]
    row["value_constraints"] = {"Chase Authentics": [{"parentName": "Sport", "parentValue": "Racing"}]}
    catalog = lookup.OptionCatalog(source)
    result = catalog.search(search("Chase Authentics"))
    assert result["results"][0]["constraints"] == row["value_constraints"]["Chase Authentics"]
    assert catalog.search(search("zzzzzzzzzzzzzzzzzzzz"))["results"] == []


class Provider:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.messages = []

    async def chat(self, messages, stream=True):
        self.messages.append(copy.deepcopy(messages))
        text = next(self.replies)
        # Split JSON across chunks like a real streaming provider.
        yield text[:11]
        yield text[11:]


def run(provider, catalog):
    async def collect():
        return [chunk async for chunk in lookup.chat_with_options(provider, [{"role": "user", "content": "Write a listing"}], catalog)]
    return asyncio.run(collect())


def test_agent_reformulates_then_uses_verified_choice_without_leaking_tool_json():
    first = json.dumps({"_option_search": [search("zzzzzzzzzzzzzzzzzzzz")]})
    second = json.dumps({"_option_search": [search("chase autentics")]})
    final = '{"fields":{"ebay_specifics.brand":"5000"}}'
    provider = Provider([first, "```json\n" + second + "\n```", final])
    source = forms()
    assert run(provider, lookup.OptionCatalog(source)) == [final]
    assert '"results": []' in provider.messages[1][-1]["content"]
    assert '"label": "Chase Authentics", "value": "5000"' in provider.messages[2][-1]["content"]
    rows = {row["path"]: row for row in source["ebay"]["fields"]}
    assert validated_values(json.loads(final), rows)["ebay_specifics.brand"][0] == "5000"
    assert not validated_values({"fields": {"ebay_specifics.brand": "invented"}}, rows)


def test_agent_can_request_a_later_page():
    provider = Provider([json.dumps({"_option_search": [search(offset=20)]}), "done"])
    assert run(provider, lookup.OptionCatalog(forms())) == ["done"]
    result = json.loads(provider.messages[1][-1]["content"].split("\n", 1)[1])[0]
    assert result["results"][0]["label"] == "Catalog brand 20"
    assert result["next_offset"] == 40


def test_protocol_errors_are_returned_to_agent_for_correction():
    provider = Provider(['{"_option_search": []}', json.dumps({"_option_search": [search()]}), "done"])
    assert run(provider, lookup.OptionCatalog(forms())) == ["done"]
    assert "one to four" in provider.messages[1][-1]["content"]


def test_lookup_loop_is_bounded(monkeypatch):
    monkeypatch.setattr(lookup, "MAX_ROUNDS", 2)
    provider = Provider([json.dumps({"_option_search": [search()]})] * 4)
    with pytest.raises(RuntimeError, match="limit reached"):
        run(provider, lookup.OptionCatalog(forms()))
    assert len(provider.messages) == 3


def test_small_dropdowns_stream_without_an_extra_call_or_tool_instructions():
    source = {"ebay": {"fields": [{"path": "color", "options": ["Red", "Blue"]}]}}
    provider = Provider(["A red shirt"])
    assert "".join(run(provider, lookup.OptionCatalog(source))) == "A red shirt"
    assert len(provider.messages[0]) == 1
    assert lookup.project_row(source["ebay"]["fields"][0]) == source["ebay"]["fields"][0]


def test_oversized_choice_metadata_does_not_overflow_context():
    source = forms()
    source["ebay"]["fields"][0]["value_constraints"] = {"Chase Authentics": [{"parentValue": "x" * 20000}]}
    result = lookup.OptionCatalog(source).search(search("Chase Authentics"))
    assert "error" in result
    assert len(json.dumps(result)) < 200


def test_declares_field_targets_before_editing_and_keeps_protocol_out_of_answer():
    catalog = lookup.OptionCatalog({'ebay': {'fields': [
        {'path': 'ebay_specifics.Size', 'label': 'Size'},
        {'path': 'ebay_specifics.Brand', 'label': 'Brand'},
    ]}})
    saved = 'Saved size 36.\n```json\n[{"op":"replace","path":"/ebay_specifics/Size","value":"36"}]\n```'
    provider = Provider(['{"_field_targets":["ebay_specifics.Size"]}', saved])
    targets = []

    async def collect():
        return [chunk async for chunk in lookup.chat_with_options(
            provider, [{'role': 'user', 'content': 'Change the eBay size to 36'}], catalog,
            on_targets=targets.append)]

    assert asyncio.run(collect()) == [saved]
    assert targets == [('ebay_specifics.Size',)]
    assert 'Field targets acknowledged' in provider.messages[1][-1]['content']


def test_unknown_and_readonly_field_targets_are_rejected_and_empty_targets_are_allowed():
    catalog = lookup.OptionCatalog({'ebay': {'fields': [
        {'path': 'ebay_specifics.Size'}, {'path': 'ebay_specifics.shipFrom', 'locked': True},
    ]}})
    provider = Provider(['{"_field_targets":["unknown"]}',
                         '{"_field_targets":["ebay_specifics.shipFrom"]}',
                         '{"_field_targets":[]}', 'Which size field do you mean?'])
    targets = []

    async def collect():
        return [chunk async for chunk in lookup.chat_with_options(
            provider, [], catalog, on_targets=targets.append)]

    assert asyncio.run(collect()) == ['Which size field do you mean?']
    assert targets == [()]
    assert 'Invalid field targets' in provider.messages[1][-1]['content']
    assert 'Invalid field targets' in provider.messages[2][-1]['content']


def test_target_handshake_is_removed_after_acknowledgement():
    catalog = lookup.OptionCatalog({'ebay': {'fields': [{'path': 'size'}]}})

    class HandshakeProvider:
        async def chat(self, messages, stream=True):
            system = '\n'.join(m['content'] for m in messages if m['role'] == 'system')
            if 'Before doing any work' in system:
                yield '{"_field_targets":["size"]}'
            else:
                yield 'Saved size 36.'

    targets = []

    async def collect():
        return [chunk async for chunk in lookup.chat_with_options(
            HandshakeProvider(), [], catalog, on_targets=targets.append)]

    assert asyncio.run(collect()) == ['Saved size 36.']
    assert targets == [('size',)]


def test_repeated_targets_do_not_expand_the_accepted_edit_scope():
    catalog = lookup.OptionCatalog({'ebay': {'fields': [{'path': 'size'}, {'path': 'brand'}]}})
    saved = 'Saved size 36.\n```json\n[{"op":"replace","path":"/size","value":"36"}]\n```'
    provider = Provider(['{"_field_targets":["size"]}',
                         '{"_field_targets":["brand"]}', saved])
    targets = []

    async def collect():
        return [chunk async for chunk in lookup.chat_with_options(
            provider, [], catalog, on_targets=targets.append)]

    assert asyncio.run(collect()) == [saved]
    assert targets == [('size',)]
    assert 'already acknowledged' in provider.messages[2][-1]['content']


def run_targets(replies, rows=None):
    catalog = lookup.OptionCatalog({'general': {'fields': rows or [
        {'path': 'category_path'}, {'path': 'department'}, {'path': 'title'},
    ]}})
    provider = Provider(replies)
    targets = []

    async def collect():
        return [chunk async for chunk in lookup.chat_with_options(
            provider, [{'role': 'system', 'content': 'Never reply with JSON-only output.'},
                       {'role': 'user', 'content': 'Move it to Men'}], catalog, on_targets=targets.append)]

    return asyncio.run(collect()), targets, provider


def test_targets_rules_override_the_no_json_only_reply_rule():
    _answer, _targets, provider = run_targets(['{"_field_targets":[]}', 'It is a men\'s shirt.'])
    system = '\n'.join(m['content'] for m in provider.messages[0] if m['role'] == 'system')
    assert 'only exception' in system


def test_base_system_prompt_stays_immutable_across_target_handshake_for_caching():
    moved = 'Moved.\n```json\n[{"op":"replace","path":"/department","value":"Men"}]\n```'
    answer, targets, provider = run_targets(['{"_field_targets":["department"]}', moved])
    assert answer == [moved]
    assert targets == [('department',)]
    assert provider.messages[0][0] == provider.messages[1][0]
    assert 'Before doing any work' not in provider.messages[0][0]['content']
    assert 'Before doing any work' in provider.messages[0][1]['content']
    assert 'Before doing any work' not in provider.messages[1][1]['content']


def test_field_targets_inside_prose_or_a_fence_are_accepted():
    reply = 'I will move it.\n```json\n{"_field_targets":["category_path","department"]}\n```'
    moved = 'Moved it to Men.\n```json\n[{"op":"replace","path":"/department","value":"Men"}]\n```'
    answer, targets, _provider = run_targets([reply, moved])
    assert answer == [moved]
    assert targets == [('category_path', 'department')]


def test_json_patch_pointer_targets_are_accepted_as_field_paths():
    moved = 'Moved.\n```json\n[{"op":"replace","path":"/department","value":"Men"}]\n```'
    answer, targets, _provider = run_targets(['{"_field_targets":["/category_path","/department"]}', moved])
    assert answer == [moved]
    assert targets == [('category_path', 'department')]


def test_invalid_targets_feedback_names_the_rejected_paths():
    _answer, _targets, provider = run_targets(['{"_field_targets":["gender"]}', '{"_field_targets":[]}', 'Ok.'])
    assert 'gender' in provider.messages[1][-1]['content']


def test_plain_answer_without_declaration_is_kept_as_a_no_change_reply():
    answer, targets, provider = run_targets(['This shirt is a men\'s medium.'])
    assert answer == ['This shirt is a men\'s medium.']
    assert targets == [()]
    assert len(provider.messages) == 1


def test_undeclared_edits_stop_quickly_with_a_clear_message():
    edit = 'Moved.\n```json\n[{"op":"replace","path":"/department","value":"Men"}]\n```'
    with pytest.raises(RuntimeError, match="which fields it would change"):
        run_targets([edit] * 20)


def test_declared_fields_answered_in_prose_are_asked_for_their_json_once():
    # Production: Ask chat declared Depop Style, then replied "I have completed the
    # request using the acknowledged fields." with no JSON, so nothing was saved.
    patch = ('Set Style to Retro and Streetwear.\n```json\n'
             '[{"op":"replace","path":"/depop_specifics/style","value":["retro","streetwear"]}]\n```')
    answer, targets, provider = run_targets(
        ['{"_field_targets":["depop_specifics.style"]}',
         'I have completed the request using the acknowledged fields.', patch],
        rows=[{'path': 'depop_specifics.style'}])
    assert answer == [patch]
    assert targets == [('depop_specifics.style',)]
    assert 'nothing was saved' in provider.messages[2][-1]['content']


def test_a_second_prose_answer_is_kept_when_no_value_is_supported():
    answer, _targets, provider = run_targets(
        ['{"_field_targets":["department"]}', 'Done.', 'The photos do not show the department.'])
    assert answer == ['The photos do not show the department.']
    assert len(provider.messages) == 3


@pytest.mark.parametrize("prose", ["Set Style to {Retro, Streetwear}.", "Set Style to [Retro]."])
def test_braces_in_prose_are_not_mistaken_for_a_saved_change(prose):
    answer, _targets, provider = run_targets(
        ['{"_field_targets":["department"]}', prose, 'Moved.\n```json\n[]\n```'])
    assert answer == ['Moved.\n```json\n[]\n```']
    assert 'nothing was saved' in provider.messages[2][-1]['content']


def test_an_empty_json_patch_is_a_complete_answer():
    answer, _targets, provider = run_targets(['{"_field_targets":["department"]}', 'No change.\n```json\n[]\n```'])
    assert answer == ['No change.\n```json\n[]\n```']
    assert len(provider.messages) == 2
