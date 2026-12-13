"""Tier A unit tests for generate_mode_schemas.py's per-mode YAML parsing and schema building."""
import pytest
import yaml

from generate_mode_schemas import NO_OVERRIDE, build_mode_schema, parse_mode_parameters


def _write_mode_yaml(directory, mode, data):
    (directory / f"{mode}.yaml").write_text(yaml.dump(data, sort_keys=False))


def test_parse_mode_parameters_distinguishes_excluded_override_and_other(tmp_path):
    # A parameter can be: excluded entirely (absent from both sections), included via
    # 'other_parameters' (main schema's own default), or included via 'overrides' with a
    # value (including an explicit null override) -- these must stay distinguishable.
    _write_mode_yaml(tmp_path, "rfd_denovo", {
        "required": ["design_length"],
        "overrides": {"design_length": "60-80", "ranking_metric": None},
        "other_parameters": ["seq_method"],
        # "hotspot_residues" intentionally omitted from both -> excluded from this mode
    })

    param_overrides, required_params = parse_mode_parameters(tmp_path)
    mode_params = param_overrides["rfd_denovo"]

    assert mode_params["design_length"] == "60-80"
    assert mode_params["ranking_metric"] is None
    assert mode_params["seq_method"] is NO_OVERRIDE
    assert "hotspot_residues" not in mode_params
    assert required_params["rfd_denovo"] == ["design_length"]


def test_parse_mode_parameters_coerces_native_yaml_types_to_strings(tmp_path):
    # Hand-written YAML may use native types (unquoted booleans/numbers) in 'overrides'; these
    # must be coerced to strings so downstream convert_value() (which expects a string or None)
    # still behaves the same regardless of how the value was authored.
    _write_mode_yaml(tmp_path, "bindcraft_denovo", {
        "overrides": {"num_designs": 8, "zip_pdbs": True},
    })

    param_overrides, _ = parse_mode_parameters(tmp_path)

    assert param_overrides["bindcraft_denovo"]["num_designs"] == "8"
    assert param_overrides["bindcraft_denovo"]["zip_pdbs"] == "True"


def test_parse_mode_parameters_defaults_missing_keys(tmp_path):
    # A mode file with none of 'required'/'overrides'/'other_parameters' should parse to empty
    # collections rather than erroring.
    _write_mode_yaml(tmp_path, "rfd4_denovo", {})

    param_overrides, required_params = parse_mode_parameters(tmp_path)

    assert param_overrides["rfd4_denovo"] == {}
    assert required_params["rfd4_denovo"] == []


def test_parse_mode_parameters_rejects_param_in_both_sections(tmp_path):
    # A param listed in both 'overrides' and 'other_parameters' is an authoring mistake (which
    # section wins would be ambiguous) and must fail loudly rather than silently pick one.
    _write_mode_yaml(tmp_path, "custom", {
        "overrides": {"num_designs": 8},
        "other_parameters": ["num_designs"],
    })

    with pytest.raises(ValueError, match="num_designs"):
        parse_mode_parameters(tmp_path)


@pytest.fixture
def tiny_main_schema():
    return {
        "$id": "https://example.com/nextflow_schema.json",
        "allOf": [{"$ref": "#/definitions/group"}],
        "definitions": {
            "group": {
                "properties": {
                    "design_mode": {"type": "string", "default": "custom"},
                    "num_designs": {"type": "integer", "default": 8},
                    "out_dir": {"type": "string", "default": "results"},
                },
            },
        },
    }


def test_build_mode_schema_keeps_main_default_for_other_parameters(tiny_main_schema):
    # A parameter included via 'other_parameters' (NO_OVERRIDE sentinel) must keep whatever
    # default the main schema already declares, untouched.
    overrides = {"num_designs": NO_OVERRIDE, "design_mode": "rfd_denovo"}
    schema = build_mode_schema(tiny_main_schema, "rfd_denovo", overrides, required=[])

    props = schema["definitions"]["group"]["properties"]
    assert props["num_designs"]["default"] == 8
    assert "out_dir" not in props  # excluded: not in overrides or other_parameters


def test_build_mode_schema_applies_explicit_null_override(tiny_main_schema):
    # A None value under 'overrides' is a real override (forcing default to null), distinct
    # from NO_OVERRIDE (keep the main schema's default).
    overrides = {"design_mode": "rfd_denovo", "num_designs": None}
    schema = build_mode_schema(tiny_main_schema, "rfd_denovo", overrides, required=[])

    assert schema["definitions"]["group"]["properties"]["num_designs"]["default"] is None
