import json
import tempfile
import unittest
from pathlib import Path

from preset_tools.mcp_server import (
    character_card_create,
    character_card_field_stats,
    character_card_get_field,
    character_card_get_summary,
    character_card_read,
    character_card_set_field,
    character_card_set_fields,
    character_card_validate,
    regex_create_script,
)


def _sample_card(**overrides) -> dict:
    card = {
        "spec": "chara_card_v3",
        "spec_version": "3.0",
        "data": {
            "name": "Test Character",
            "description": "A test description.",
            "personality": "Friendly.",
            "scenario": "A test scenario.",
            "first_mes": "Hello!",
            "mes_example": "",
            "creator": "",
            "creator_notes": "",
            "system_prompt": "",
            "post_history_instructions": "",
            "tags": ["test", "unit"],
            "alternate_greetings": [],
            "character_version": "1.0",
            "extensions": {
                "talkativeness": 0.5,
                "world": "",
                "depth_prompt": {"prompt": "", "depth": 4, "role": "system"},
            },
        },
    }
    card["data"].update(overrides)
    return card


class CharacterCardToolsTest(unittest.IsolatedAsyncioTestCase):
    async def test_create_card_with_file_payloads_and_lumiverse_bundle(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            base = Path(tmpdir)
            output = base / "card.json"
            description = base / "description.txt"
            greetings = base / "greetings.json"
            lore = base / "lore.json"
            regex = base / "regex.json"
            alternates = base / "variants.json"
            exact = "{{char}} describes café lore.\r\nLiteral \\n stays.\r\n"
            description.write_bytes(exact.encode("utf-8"))
            greetings.write_text(json.dumps(["Second greeting!"]), encoding="utf-8")
            lore.write_text(json.dumps({"name": "Locations", "entries": [
                {"keys": ["station"], "content": "A foggy station", "enabled": True},
            ]}), encoding="utf-8")
            variants = {"description": [{"id": "future", "label": "Time skip", "content": "Older."}]}
            alternates.write_text(json.dumps(variants), encoding="utf-8")
            created_regex = json.loads(await regex_create_script(
                str(regex), "Cleanup", "cleanup", "<note>.*?</note>", "", container="standalone",
            ))
            self.assertTrue(created_regex["ok"], created_regex)

            result = json.loads(await character_card_create(
                str(output), "  Aiko  ", fields={"first_mes": "Hello!", "tags": ["fantasy"]},
                field_files={"description": str(description), "alternate_greetings": str(greetings),
                             "character_book": str(lore), "extensions.alternate_fields": str(alternates)},
                greeting_titles={0: "First Meeting", 1: "Second Meeting"}, regex_scripts_file=str(regex),
            ))
            self.assertTrue(result["ok"], result)
            self.assertNotIn(exact, str(result))
            self.assertIn("revision", result["result"])
            card = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(card["spec_version"], "3.0")
            data = card["data"]
            self.assertEqual(data["name"], "Aiko")
            self.assertEqual(data["description"], exact)
            self.assertEqual(data["group_only_greetings"], [])
            self.assertEqual(data["character_book"]["entries"][0]["keys"], ["station"])
            ext = data["extensions"]
            self.assertEqual(ext["alternate_fields"], variants)
            self.assertEqual(ext["lumiverse_modules"]["regex_scripts"][0]["script_id"], "cleanup")
            titles = ext["greeting_tools"]
            self.assertEqual(titles["mainGreeting"]["title"], "First Meeting")
            self.assertEqual(titles["greetings"][titles["indexMap"]["0"]]["title"], "Second Meeting")

            before = output.read_bytes()
            collision = json.loads(await character_card_create(str(output), "New name"))
            self.assertFalse(collision["ok"])
            self.assertEqual(output.read_bytes(), before)

    async def test_create_rejects_invalid_or_conflicting_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            file = base / "greetings.json"
            file.write_text('["Greeting", 123]', encoding="utf-8")
            output = base / "card.json"
            invalid = json.loads(await character_card_create(
                str(output), "Name", field_files={"alternate_greetings": str(file)},
            ))
            self.assertFalse(invalid["ok"])
            self.assertIn("'alternate_greetings' must be an array of strings", invalid["detail"]["errors"])
            self.assertFalse(output.exists())
            duplicate = json.loads(await character_card_create(
                str(output), "Name", fields={"description": "inline"}, field_files={"description": str(file)},
            ))
            self.assertFalse(duplicate["ok"])
            self.assertIn("Choose one input source", duplicate["error"])
            self.assertFalse(output.exists())

    async def test_edit_flat_and_wrapped_cards_without_converting_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            text = base / "alternate.txt"
            text.write_bytes(b"New greeting\r\n{{user}}!")
            for spec in ("flat", "chara_card_v2"):
                with self.subTest(spec=spec):
                    path = base / f"{spec}.json"
                    data = {"name": "Original", "alternate_greetings": ["Greeting"], "unknown": {"keep": True}}
                    card = data if spec == "flat" else {"spec": spec, "spec_version": "2.0", "data": data, "custom": 42}
                    path.write_text(json.dumps(card), encoding="utf-8-sig")
                    summary = json.loads(await character_card_get_summary(str(path), include_values=False))
                    self.assertEqual(summary["result"]["format"], spec)
                    self.assertNotIn("value", summary["result"]["summary"]["alternate_greetings"])
                    expected_revision = summary["result"]["revision"]

                    result = json.loads(await character_card_set_fields(
                        str(path), field_files={"alternate_greetings.0": str(text)}, expected_revision=expected_revision,
                    ))
                    self.assertTrue(result["ok"], result)
                    data["alternate_greetings"][0] = "New greeting\r\n{{user}}!"
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8")), card)

                    value = json.loads(await character_card_get_field(str(path), "alternate_greetings.0"))
                    self.assertEqual(value["result"]["value"], data["alternate_greetings"][0])
                    stale = json.loads(await character_card_set_field(
                        str(path), "name", "Stale", expected_revision=expected_revision,
                    ))
                    self.assertEqual(stale["error"], "RevisionConflict")

    async def test_invalid_batch_leaves_card_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "card.json"
            before = json.dumps(_sample_card()).encode()
            path.write_bytes(before)
            response = json.loads(await character_card_set_fields(
                str(path), updates={"description": "Edited", "first_mes": ["Wrong type"]},
            ))
            self.assertFalse(response["ok"])
            self.assertIn("'first_mes' must be a string", response["detail"]["errors"])
            self.assertEqual(path.read_bytes(), before)

    async def test_validate_reports_bad_wrappers_and_malformed_variants(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "card.json"
            for card in (
                [1, 2], {"spec": "chara_card_v3", "data": []}, _sample_card(name="   "),
                _sample_card(extensions={"alternate_fields": {"description": [{}]}}),
                _sample_card(extensions={"custom": {"invalid_number": float("inf")}}),
                _sample_card(character_book={"entries": ["wrong"]}),
            ):
                with self.subTest(card=card):
                    path.write_text(json.dumps(card), encoding="utf-8")
                    response = json.loads(await character_card_validate(str(path)))
                    self.assertTrue(response["ok"], response)
                    self.assertFalse(response["result"]["ok"])

    async def test_validate_passes_for_good_card(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps(_sample_card()))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_validate(path=rel)
            result = json.loads(raw)
            self.assertTrue(result["ok"])
            self.assertTrue(result["result"]["ok"])
            self.assertEqual(result["result"]["errors"], [])

    async def test_validate_fails_for_missing_data(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps({"spec": "chara_card_v3"}))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_validate(path=rel)
            result = json.loads(raw)
            self.assertTrue(result["ok"])
            self.assertFalse(result["result"]["ok"])
            self.assertIn("Missing top-level 'data' key", result["result"]["errors"])

    async def test_read_whole_data(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps(_sample_card()))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_read(path=rel)
            result = json.loads(raw)
            self.assertTrue(result["ok"])
            self.assertEqual(result["result"]["data"]["name"], "Test Character")

    async def test_read_filtered_fields(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps(_sample_card()))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_read(path=rel, fields=["name", "scenario"])
            result = json.loads(raw)
            self.assertTrue(result["ok"])
            self.assertEqual(result["result"]["fields"]["name"], "Test Character")
            self.assertEqual(result["result"]["fields"]["scenario"], "A test scenario.")
            self.assertNotIn("description", result["result"]["fields"])

    async def test_get_field_dot_notation(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps(_sample_card()))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_get_field(path=rel, field="extensions.talkativeness")
            result = json.loads(raw)
            self.assertTrue(result["ok"])
            self.assertEqual(result["result"]["value"], 0.5)

    async def test_set_field_and_save(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps(_sample_card()))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_set_field(path=rel, field="personality", value="Grumpy.")
            result = json.loads(raw)
            self.assertTrue(result["ok"])
            self.assertTrue(result["result"]["saved"])

            saved = json.loads(path.read_text())
            self.assertEqual(saved["data"]["personality"], "Grumpy.")

    async def test_set_field_dot_notation_creates_intermediate_dict(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps(_sample_card()))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_set_field(
                path=rel, field="extensions.custom.foo", value="bar"
            )
            result = json.loads(raw)
            self.assertTrue(result["ok"])

            saved = json.loads(path.read_text())
            self.assertEqual(saved["data"]["extensions"]["custom"]["foo"], "bar")

    async def test_get_summary(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps(_sample_card()))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_get_summary(path=rel)
            result = json.loads(raw)
            self.assertTrue(result["ok"])
            summary = result["result"]["summary"]
            self.assertEqual(summary["name"]["chars"], len("Test Character"))
            self.assertEqual(summary["tags"]["items"], 2)
            self.assertIn("talkativeness", summary["extensions"])

    async def test_set_fields_batch(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps(_sample_card()))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_set_fields(
                path=rel,
                updates={
                    "name": "Updated Name",
                    "extensions.talkativeness": 0.8,
                },
            )
            result = json.loads(raw)
            self.assertTrue(result["ok"])
            self.assertEqual(result["result"]["updated_fields"], ["name", "extensions.talkativeness"])

            saved = json.loads(path.read_text())
            self.assertEqual(saved["data"]["name"], "Updated Name")
            self.assertEqual(saved["data"]["extensions"]["talkativeness"], 0.8)

    async def test_field_stats(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmpdir:
            path = Path(tmpdir) / "card.json"
            path.write_text(json.dumps(_sample_card()))
            rel = path.relative_to(Path.cwd()).as_posix()

            raw = await character_card_field_stats(path=rel, field="description")
            result = json.loads(raw)
            self.assertTrue(result["ok"])
            self.assertEqual(result["result"]["chars"], len("A test description."))
            self.assertEqual(result["result"]["type"], "str")
