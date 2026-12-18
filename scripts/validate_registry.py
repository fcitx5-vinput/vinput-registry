#!/usr/bin/env python3
"""Registry integrity and consistency validator for vinput-registry.

Validates:
1. JSON syntax across registry/ and i18n/
2. Schema requirements for providers.json, models.json, adapters.json, triggers.json, and receivers.json
3. Local script file and README existence for managed resources
4. Fallback URL mirrors (raw.githubusercontent.com, gh-proxy.com, ghfast.top)
5. i18n key parity and completeness for all registered items
"""

import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import tomllib

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_DIR = ROOT / "registry"
I18N_DIR = ROOT / "i18n"
RESOURCES_DIR = ROOT / "resources"

# First vremote release using this format. Patch releases can share a schema.
REMOTE_SCHEMA_VERSION = "0.2.0"

EXPECTED_MIRRORS = [
    "https://raw.githubusercontent.com/vinput-universe/vinput-registry/main/",
    "https://gh-proxy.com/https://raw.githubusercontent.com/vinput-universe/vinput-registry/main/",
    "https://ghfast.top/https://raw.githubusercontent.com/vinput-universe/vinput-registry/main/",
]


def load_json(path: Path) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        print(f"Error loading {path}: {exc}", file=sys.stderr)
        sys.exit(1)


def validate_mirrors(urls: list[str], item_id: str) -> list[str]:
    errors = []
    if len(urls) < 3:
        errors.append(f"[{item_id}] script_urls must contain at least 3 mirrors, got {len(urls)}")
        return errors

    for i, prefix in enumerate(EXPECTED_MIRRORS):
        if not urls[i].startswith(prefix):
            errors.append(f"[{item_id}] mirror #{i + 1} expected to start with '{prefix}', got '{urls[i]}'")
    return errors


def validate_resource_version_and_sha(item: dict[str, Any], script_path: Path, item_id: str) -> list[str]:
    errors = []
    version = item.get("version", "")
    if not version:
        errors.append(f"[{item_id}] Missing 'version' field")
    elif not re.match(r"^\d+\.\d+\.\d+$", version):
        errors.append(f"[{item_id}] Invalid version format '{version}', expected SemVer (e.g. '1.0.0')")

    declared_sha = item.get("sha256", "")
    if not declared_sha:
        errors.append(f"[{item_id}] Missing 'sha256' field")
    elif not re.match(r"^[a-f0-9]{64}$", declared_sha):
        errors.append(f"[{item_id}] Invalid sha256 format: '{declared_sha}'")
    elif script_path.is_file():
        actual_sha = hashlib.sha256(script_path.read_bytes()).hexdigest()
        if actual_sha != declared_sha:
            errors.append(f"[{item_id}] sha256 mismatch: declared '{declared_sha}', actual '{actual_sha}'")

    vinput_ver = item.get("vinput_version", "")
    if not vinput_ver:
        errors.append(f"[{item_id}] Missing 'vinput_version' field")
    elif not re.match(r"^(>=|<=|>|<|=)?\s*\d+\.\d+\.\d+(\s*,\s*(>=|<=|>|<|=)?\s*\d+\.\d+\.\d+)?$", vinput_ver):
        errors.append(f"[{item_id}] Invalid vinput_version format '{vinput_ver}', expected e.g. '>= 2.0.0'")

    return errors


def validate_providers() -> tuple[list[str], set[str]]:
    errors = []
    ids = set()
    data = load_json(REGISTRY_DIR / "providers.json")
    items = data.get("items", [])

    for item in items:
        item_id = item.get("id", "")
        if not item_id:
            errors.append("Found provider item without 'id'")
            continue
        if item_id in ids:
            errors.append(f"Duplicate provider id: {item_id}")
        ids.add(item_id)

        tokens = item_id.split(".")
        if len(tokens) < 2 or tokens[0] != "provider":
            errors.append(f"[{item_id}] Invalid provider id format, expected 'provider.<path>'")
            continue

        short_id = item.get("short_id", "")
        if not short_id:
            errors.append(f"[{item_id}] Missing 'short_id'")

        # Local files check: tokens[1..N]
        rel_path = Path(*tokens[1:])
        script_path = RESOURCES_DIR / "providers" / rel_path / "entry.py"
        readme_path = RESOURCES_DIR / "providers" / rel_path / "README.md"
        if not script_path.is_file():
            errors.append(f"[{item_id}] Missing local entry file: {script_path.relative_to(ROOT)}")
        if not readme_path.is_file():
            errors.append(f"[{item_id}] Missing local README file: {readme_path.relative_to(ROOT)}")
        errors.extend(validate_resource_version_and_sha(item, script_path, item_id))

        script_urls = item.get("script_urls", [])
        errors.extend(validate_mirrors(script_urls, item_id))

        # Validate envs
        for env in item.get("envs", []):
            env_name = env.get("name", "")
            if not env_name.startswith("VINPUT_ASR_"):
                errors.append(f"[{item_id}] Env '{env_name}' violates VINPUT_ASR_* namespace convention")
            if "required" not in env or not isinstance(env["required"], bool):
                errors.append(f"[{item_id}] Env '{env_name}' missing boolean 'required' field")

    return errors, ids


def validate_scripted_resource(kind: str, env_prefix: str | None) -> tuple[list[str], set[str]]:
    """Validate a script-based resource catalog.

    Resolves relative path dynamically from ID tokens after the kind prefix:
    <kind>.<segment1>[.<segment2>...] -> resources/<kind>s/<segment1>/[<segment2>/...]
    """
    errors = []
    ids = set()
    data = load_json(REGISTRY_DIR / f"{kind}s.json")
    items = data.get("items", [])

    for item in items:
        item_id = item.get("id", "")
        if not item_id:
            errors.append(f"Found {kind} item without 'id'")
            continue
        if item_id in ids:
            errors.append(f"Duplicate {kind} id: {item_id}")
        ids.add(item_id)

        tokens = item_id.split(".")
        if len(tokens) < 2 or tokens[0] != kind:
            errors.append(f"[{item_id}] Invalid {kind} id format, expected '{kind}.<path>'")
            continue

        short_id = item.get("short_id", "")
        if not short_id:
            errors.append(f"[{item_id}] Missing 'short_id'")

        # Local files check: tokens[1:] -> resources/<kind>s/<segment1>/...
        rel_path = Path(*tokens[1:])
        script_path = RESOURCES_DIR / f"{kind}s" / rel_path / "entry.py"
        readme_path = RESOURCES_DIR / f"{kind}s" / rel_path / "README.md"
        if not script_path.is_file():
            errors.append(f"[{item_id}] Missing local entry file: {script_path.relative_to(ROOT)}")
        if not readme_path.is_file():
            errors.append(f"[{item_id}] Missing local README file: {readme_path.relative_to(ROOT)}")
        errors.extend(validate_resource_version_and_sha(item, script_path, item_id))

        script_urls = item.get("script_urls", [])
        errors.extend(validate_mirrors(script_urls, item_id))

        # Validate envs
        for env in item.get("envs", []):
            env_name = env.get("name", "")
            if not env_name:
                errors.append(f"[{item_id}] {kind.capitalize()} env has empty name")
            elif env_prefix and not env_name.startswith(env_prefix):
                errors.append(f"[{item_id}] Env '{env_name}' violates {env_prefix}* namespace convention")
            if "required" not in env or not isinstance(env["required"], bool):
                errors.append(f"[{item_id}] Env '{env_name}' missing boolean 'required' field")

    return errors, ids


def validate_adapters() -> tuple[list[str], set[str]]:
    return validate_scripted_resource("adapter", env_prefix=None)


def validate_triggers() -> tuple[list[str], set[str]]:
    return validate_scripted_resource("trigger", env_prefix="VINPUT_TRIGGER_")


def validate_receivers() -> tuple[list[str], set[str]]:
    return validate_scripted_resource("receiver", env_prefix="VINPUT_RECEIVER_")


def validate_models() -> tuple[list[str], set[str]]:
    errors = []
    ids = set()
    data = load_json(REGISTRY_DIR / "models.json")
    items = data.get("items", [])

    for item in items:
        item_id = item.get("id", "")
        if not item_id:
            errors.append("Found model item without 'id'")
            continue
        if item_id in ids:
            errors.append(f"Duplicate model id: {item_id}")
        ids.add(item_id)

        if not re.match(r"^model\.[a-zA-Z0-9_\-.]+$", item_id):
            errors.append(f"[{item_id}] Invalid model id format, expected 'model.<backend>.<name>'")

        short_id = item.get("short_id", "")
        if not short_id:
            errors.append(f"[{item_id}] Missing 'short_id'")

        urls = item.get("urls", [])
        if not urls:
            errors.append(f"[{item_id}] Missing download 'urls'")

        sha256 = item.get("sha256", "")
        if not sha256 or len(sha256) != 64:
            errors.append(f"[{item_id}] Invalid or missing sha256 checksum: '{sha256}'")

        if item.get("size_bytes", 0) <= 0:
            errors.append(f"[{item_id}] Missing or non-positive 'size_bytes'")

        if not item.get("language"):
            errors.append(f"[{item_id}] Missing 'language' field")

        # Validate vinput_model
        vm = item.get("vinput_model")
        if not vm or not isinstance(vm, dict):
            errors.append(f"[{item_id}] Missing or non-object 'vinput_model'")
            continue

        backend = vm.get("backend", "")
        runtime = vm.get("runtime", "")
        if backend not in ("sherpa-offline", "sherpa-streaming"):
            errors.append(
                f"[{item_id}] vinput_model.backend must be sherpa-offline or sherpa-streaming, got '{backend}'"
            )
        if backend == "sherpa-offline" and runtime != "offline":
            errors.append(
                f"[{item_id}] vinput_model.backend sherpa-offline requires runtime 'offline', got '{runtime}'"
            )
        if backend == "sherpa-streaming" and runtime != "online":
            errors.append(
                f"[{item_id}] vinput_model.backend sherpa-streaming requires runtime 'online', got '{runtime}'"
            )

        if not vm.get("family"):
            errors.append(f"[{item_id}] vinput_model missing required 'family' field")

        if not isinstance(vm.get("recognizer"), dict):
            errors.append(f"[{item_id}] vinput_model missing 'recognizer' object")
        if not isinstance(vm.get("model"), dict):
            errors.append(f"[{item_id}] vinput_model missing 'model' object")

    return errors, ids


def validate_remote_svg(svg_path: Path, button_ids: list[str], item_id: str) -> list[str]:
    errors: list[str] = []
    try:
        root = ET.parse(svg_path).getroot()
    except Exception as exc:
        return [f"[{item_id}] Failed to parse SVG '{svg_path.relative_to(ROOT)}': {exc}"]

    if not root.attrib.get("viewBox"):
        errors.append(f"[{item_id}] layout.svg missing required 'viewBox' attribute")

    forbidden_tags = {"script", "foreignObject", "text"}
    svg_ids: set[str] = set()
    for elem in root.iter():
        local_tag = elem.tag.rsplit("}", 1)[-1]
        if local_tag in forbidden_tags:
            errors.append(f"[{item_id}] layout.svg contains forbidden <{local_tag}> element")
        elem_id = elem.attrib.get("id")
        if elem_id:
            svg_ids.add(elem_id)

    if "body" not in svg_ids:
        errors.append(f"[{item_id}] layout.svg missing required id='body' element")

    for btn_id in button_ids:
        expected_id = f"btn-{btn_id}"
        if expected_id not in svg_ids:
            errors.append(f"[{item_id}] layout.svg missing element id='{expected_id}' for button '{btn_id}'")

    return errors


def validate_remotes() -> tuple[list[str], set[str], list[tuple[str, str]]]:
    errors: list[str] = []
    ids: set[str] = set()
    button_refs: list[tuple[str, str]] = []
    remotes_json = REGISTRY_DIR / "remotes.json"
    if not remotes_json.is_file():
        return errors, ids, button_refs

    data = load_json(remotes_json)
    for item in data.get("items", []):
        item_id = item.get("id", "")
        if not item_id:
            errors.append("Found remote item without 'id'")
            continue
        if item_id in ids:
            errors.append(f"Duplicate remote id: {item_id}")
        ids.add(item_id)

        tokens = item_id.split(".")
        if len(tokens) < 3 or tokens[0] != "remote":
            errors.append(f"[{item_id}] Invalid remote id format, expected 'remote.<vendor>.<name>'")
            continue

        if not item.get("short_id"):
            errors.append(f"[{item_id}] Missing 'short_id'")

        rel_path = Path(*tokens[1:])
        profile_path = RESOURCES_DIR / "remotes" / rel_path / "profile.toml"
        layout_path = RESOURCES_DIR / "remotes" / rel_path / "layout.svg"
        readme_path = RESOURCES_DIR / "remotes" / rel_path / "README.md"

        for label, fpath in (
            ("profile.toml", profile_path),
            ("layout.svg", layout_path),
            ("README.md", readme_path),
        ):
            if not fpath.is_file():
                errors.append(f"[{item_id}] Missing local {label}: {fpath.relative_to(ROOT)}")

        errors.extend(validate_mirrors(item.get("profile_urls", []), f"{item_id}:profile_urls"))
        errors.extend(validate_mirrors(item.get("layout_urls", []), f"{item_id}:layout_urls"))

        for sha_field, fpath in (("profile_sha256", profile_path), ("layout_sha256", layout_path)):
            declared = item.get(sha_field, "")
            if not re.match(r"^[a-f0-9]{64}$", declared):
                errors.append(f"[{item_id}] Invalid or missing '{sha_field}': '{declared}'")
            elif fpath.is_file():
                actual = hashlib.sha256(fpath.read_bytes()).hexdigest()
                if actual != declared:
                    errors.append(f"[{item_id}] {sha_field} mismatch: declared '{declared}', actual '{actual}'")

        version = item.get("version", "")
        if not re.match(r"^\d+\.\d+\.\d+$", version):
            errors.append(f"[{item_id}] Invalid version format '{version}'")

        if "vremote_version" in item:
            errors.append(f"[{item_id}] unexpected vremote_version, expected schema_version")
        schema = item.get("schema_version")
        if schema != REMOTE_SCHEMA_VERSION:
            errors.append(f"[{item_id}] expected schema_version '{REMOTE_SCHEMA_VERSION}', got {schema!r}")

        if profile_path.is_file():
            try:
                profile_data = tomllib.loads(profile_path.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append(f"[{item_id}] Failed to parse profile.toml: {exc}")
                continue
            if profile_data.get("schema_version") != REMOTE_SCHEMA_VERSION:
                errors.append(f"[{item_id}] profile.toml schema_version must be '{REMOTE_SCHEMA_VERSION}'")
            if profile_data.get("meta", {}).get("id") != item_id:
                errors.append(f"[{item_id}] profile.toml meta.id does not match registry id")
            audio = profile_data.get("audio", {})
            if isinstance(audio, dict):
                if "mic_trigger" in audio:
                    errors.append(f"[{item_id}] deprecated 'audio.mic_trigger' found; use 'audio.interaction_model'")
                interaction = audio.get("interaction_model", "auto")
                if interaction not in {"auto", "on_request", "press_to_talk", "hold_to_talk"}:
                    errors.append(f"[{item_id}] invalid audio.interaction_model '{interaction}'")
            valid_mic_ops = {"hold_to_talk", "toggle_capture", "toggle_mute", "toggle_vinput_sync"}
            for binding in profile_data.get("input", {}).get("bindings", []):
                action = binding.get("action", {}) if isinstance(binding, dict) else {}
                if isinstance(action, dict) and action.get("type") == "mic":
                    op = action.get("op")
                    if op not in valid_mic_ops:
                        errors.append(f"[{item_id}] invalid mic action op '{op}'")
            buttons = profile_data.get("input", {}).get("buttons", [])
            btn_ids = [b["id"] for b in buttons if isinstance(b, dict) and "id" in b]
            for btn_id in btn_ids:
                button_refs.append((item_id, btn_id))
            if layout_path.is_file():
                errors.extend(validate_remote_svg(layout_path, btn_ids, item_id))

    return errors, ids, button_refs


def validate_i18n(all_ids: set[str], remote_buttons: list[tuple[str, str]]) -> list[str]:
    errors = []
    en_path = I18N_DIR / "en_US.json"
    zh_path = I18N_DIR / "zh_CN.json"

    en = load_json(en_path)
    zh = load_json(zh_path)

    # Check that each registered ID has title & description in both languages
    for res_id in all_ids:
        title_key = f"{res_id}.title"
        desc_key = f"{res_id}.description"

        if title_key not in en:
            errors.append(f"[i18n] Missing '{title_key}' in {en_path.name}")
        if desc_key not in en:
            errors.append(f"[i18n] Missing '{desc_key}' in {en_path.name}")
        if title_key not in zh:
            errors.append(f"[i18n] Missing '{title_key}' in {zh_path.name}")
        if desc_key not in zh:
            errors.append(f"[i18n] Missing '{desc_key}' in {zh_path.name}")

    # Check that each remote button has either <remote_id>.button.<btn> or remote.button.<btn>
    for remote_id, btn_id in remote_buttons:
        device_key = f"{remote_id}.button.{btn_id}"
        shared_key = f"remote.button.{btn_id}"
        for lang_name, catalog in ((en_path.name, en), (zh_path.name, zh)):
            if device_key not in catalog and shared_key not in catalog:
                errors.append(f"[i18n] Missing button label '{device_key}' or '{shared_key}' in {lang_name}")

    # Check key parity between en_US and zh_CN
    en_keys = set(en.keys())
    zh_keys = set(zh.keys())
    only_in_en = en_keys - zh_keys
    only_in_zh = zh_keys - en_keys

    for k in only_in_en:
        errors.append(f"[i18n] Key '{k}' present in {en_path.name} but missing in {zh_path.name}")
    for k in only_in_zh:
        errors.append(f"[i18n] Key '{k}' present in {zh_path.name} but missing in {en_path.name}")

    return errors


def main() -> int:
    all_errors = []

    provider_errors, provider_ids = validate_providers()
    adapter_errors, adapter_ids = validate_adapters()
    trigger_errors, trigger_ids = validate_triggers()
    receiver_errors, receiver_ids = validate_receivers()
    model_errors, model_ids = validate_models()
    remote_errors, remote_ids, remote_buttons = validate_remotes()

    all_errors.extend(provider_errors)
    all_errors.extend(adapter_errors)
    all_errors.extend(trigger_errors)
    all_errors.extend(receiver_errors)
    all_errors.extend(model_errors)
    all_errors.extend(remote_errors)

    all_ids = provider_ids | adapter_ids | trigger_ids | receiver_ids | model_ids | remote_ids
    i18n_errors = validate_i18n(all_ids, remote_buttons)
    all_errors.extend(i18n_errors)

    if all_errors:
        print(f"Validation failed with {len(all_errors)} error(s):", file=sys.stderr)
        for err in all_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        f"Validation passed: {len(provider_ids)} providers, {len(adapter_ids)} adapters, "
        f"{len(trigger_ids)} triggers, {len(receiver_ids)} receivers, {len(model_ids)} models, "
        f"{len(remote_ids)} remotes. All files and i18n keys verified."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
