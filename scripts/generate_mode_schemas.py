import argparse
import json
import copy
from pathlib import Path

import yaml

# Sentinel marking a parameter that should be included in a mode's schema but with no
# default override (i.e. a name listed in that mode's YAML 'other_parameters' list).
NO_OVERRIDE = object()


def parse_mode_parameters(mode_params_dir):
    """
    Parse the per-mode YAML files in `mode_params_dir` (one file per mode, named
    `<mode>.yaml`, see schemas/mode_parameters/) into a dict of {mode: {param: value}} plus a
    dict of {mode: [required_param, ...]} read from each file's `required` list.

    Each file has three top-level keys:
      required:         list of mode-specific parameter names that must be required for this
                        mode (drives the `required` list of whichever definition group each
                        named parameter lives in, e.g. `mode_specific_parameters` for
                        `input_pdb`).
      overrides:        mapping of parameter -> value, for parameters whose main-schema
                        default should be overridden for this mode (a `null` value is a valid
                        override, forcing the generated default to null).
      other_parameters: list of parameter names to include in this mode's schema using the
                        main schema's own default, unchanged.
    A parameter not listed under either `overrides` or `other_parameters` is excluded from
    this mode's schema entirely, even if it's present in the main schema.
    """
    param_overrides = {}
    required_params = {}
    for yaml_file in sorted(Path(mode_params_dir).glob('*.yaml')):
        mode = yaml_file.stem
        with open(yaml_file, encoding='utf-8') as f:
            data = yaml.safe_load(f) or {}
        overrides = data.get('overrides') or {}
        other_parameters = data.get('other_parameters') or []

        duplicates = set(overrides) & set(other_parameters)
        if duplicates:
            raise ValueError(
                f"{yaml_file}: {sorted(duplicates)} listed in both 'overrides' and "
                "'other_parameters' -- a parameter must only appear in one."
            )

        mode_params = {
            param: (None if value is None else str(value))
            for param, value in overrides.items()
        }
        for param in other_parameters:
            mode_params[param] = NO_OVERRIDE
        param_overrides[mode] = mode_params
        required_params[mode] = list(data.get('required') or [])
    return param_overrides, required_params

def convert_value(value, schema_param):
    """
    Convert a string override value to the appropriate type based on schema definition.
    """
    if value is None:
        return None
    if schema_param.get('type') == 'boolean':
        return value.lower() == 'true'
    if schema_param.get('type') == 'integer':
        try:
            return int(value)
        except Exception:
            return value
    if schema_param.get('type') == 'number':
        try:
            return float(value)
        except Exception:
            return value
    if value.lower() == 'null':
        return None
    # Try to parse as JSON (for arrays etc.)
    try:
        return json.loads(value)
    except Exception:
        return value

def build_mode_schema(main_schema, mode, overrides, required):
    """
    Build a mode-specific schema, applying parameter overrides only where specified.
    `required` is the mode's list of required mode-specific parameter names, from the
    mode's YAML file's 'required' list.
    """
    schema = copy.deepcopy(main_schema)
    schema['title'] = f"{mode} pipeline parameters"
    schema['description'] = f"Parameters for {mode} mode"
    schema['$id'] = main_schema['$id'].rsplit('/', 1)[0] + f"/nextflow_schema_{mode}.json"

    # For each definition section, filter and override defaults as needed
    for defn_name, defn in schema['definitions'].items():
        if 'properties' not in defn:
            continue
        filtered = {}
        for param, prop in defn['properties'].items():
            if param in overrides:
                prop = copy.deepcopy(prop)
                override_val = overrides[param]
                if override_val is not NO_OVERRIDE:
                    prop['default'] = convert_value(override_val, prop)
                filtered[param] = prop
        defn['properties'] = filtered

        # Required params come from this definition's pre-existing required list (e.g.
        # essential_parameters) plus the mode's YAML 'required' list, wherever those
        # mode-specific params now live (e.g. rfdiffusion_advanced_parameters).
        combined_required = set(defn.get('required', [])) | set(required)
        filtered_required = [p for p in filtered if p in combined_required]
        if filtered_required:
            defn['required'] = filtered_required
        elif 'required' in defn:
            del defn['required']

    # Special handling for design_mode
    for defn in schema['definitions'].values():
        if 'design_mode' in defn.get('properties', {}):
            prop = defn['properties']['design_mode']
            prop['description'] = "Pipeline mode."
            
            if mode == 'custom':
                # Set full enum list for custom mode
                prop['enum'] = [
                    "bindcraft_denovo",
                    "boltzgen_denovo",
                    "boltzgen_motifscaff",
                    "rfd4_denovo",
                    "rfd_denovo",
                    "rfd_foldcond",
                    "rfd_motifscaff",
                    "rfd_partialdiff"
                ]
                # Preserve default if specified in the mode's YAML file
                override_val = overrides.get('design_mode')
                if override_val is not None and override_val is not NO_OVERRIDE:
                    prop['default'] = convert_value(override_val, prop)
            else:
                # For non-custom modes, set single enum value
                override_val = overrides.get('design_mode', mode)
                if override_val is NO_OVERRIDE:
                    override_val = mode
                val = convert_value(override_val, prop)
                prop['enum'] = [val]
                prop['default'] = val

    # Drop definitions left with no properties (e.g. an engine's advanced
    # parameters group when that engine isn't used by this mode) and their
    # corresponding allOf $ref, so the Seqera launch form doesn't show empty groups.
    empty_defns = {
        name for name, defn in schema['definitions'].items()
        if not defn.get('properties')
    }
    for name in empty_defns:
        del schema['definitions'][name]
    schema['allOf'] = [
        ref for ref in schema['allOf']
        if ref.get('$ref', '').rsplit('/', 1)[-1] not in empty_defns
    ]

    return schema


def main():
    parser = argparse.ArgumentParser(
        description="Generate mode-specific Nextflow schemas from a main schema and per-mode YAML files."
    )
    parser.add_argument(
        "-s", "--schema", type=str, default="nextflow_schema.json",
        help="Path to the main schema JSON file (default: nextflow_schema.json)"
    )
    parser.add_argument(
        "-c", "--mode-parameters-dir", dest="mode_parameters_dir", type=str,
        default="schemas/mode_parameters",
        help="Path to the directory of per-mode parameter-override YAML files "
             "(default: schemas/mode_parameters)"
    )
    parser.add_argument(
        "-o", "--output", type=str, default="schemas",
        help="Directory to write generated schemas (default: schemas)"
    )
    parser.add_argument(
        "-m", "--modes", nargs="*", default=None,
        help="Optional: Only generate schemas for these modes (space separated)"
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true",
        help="Enable verbose output"
    )
    args = parser.parse_args()

    # Load files
    with open(args.schema) as f:
        main_schema = json.load(f)
    param_overrides, required_params = parse_mode_parameters(args.mode_parameters_dir)

    # Filter modes if requested
    modes = args.modes if args.modes else list(param_overrides.keys())
    output_dir = Path(args.output)
    output_dir.mkdir(exist_ok=True)

    for mode in modes:
        if mode not in param_overrides:
            print(f"Warning: mode '{mode}' not found in {args.mode_parameters_dir}, skipping.")
            continue
        schema = build_mode_schema(main_schema, mode, param_overrides[mode], required_params.get(mode, []))
        out_file = output_dir / f"nextflow_schema_{mode}.json"
        with open(out_file, "w") as f:
            json.dump(schema, f, indent=2)
        if args.verbose:
            print(f"Wrote {out_file} with {len(param_overrides[mode])} parameters.")

if __name__ == "__main__":
    main()
