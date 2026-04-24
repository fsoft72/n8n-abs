#!/usr/bin/env python3
import argparse
import json
import re
import sys


def replace_params(params_dict, parent_name):
    """Replaces relative $json references with absolute node references."""
    s = json.dumps(params_dict, ensure_ascii=False)
    safe = parent_name.replace("'", "\\'")
    ref = f"$('{safe}').first().json"

    # dot notation: $json.field
    s = re.sub(r"\$(?:input\.item\.)?json\.([a-zA-Z0-9_]+)", rf"{ref}.\1", s)
    # double-quoted bracket: $json["field"]
    s = re.sub(r'\$(?:input\.item\.)?json\["([^"]+)"\]', rf'{ref}["\1"]', s)
    # single-quoted bracket: $json['field']
    s = re.sub(r"\$(?:input\.item\.)?json\['([^']+)'\]", rf"{ref}['\1']", s)
    # bare $json
    s = re.sub(r"(?<![A-Za-z0-9_])\$(?:input\.item\.)?json(?![.\[a-zA-Z0-9_])", ref, s)

    return json.loads(s)


def replace_named_references(params_dict, renamed_map):
    """Replace named node references ($("name") / $('name')) with new names."""
    s = json.dumps(params_dict, ensure_ascii=False)

    for old, new in renamed_map.items():
        if old == new:
            continue
        # escaped double-quotes form (inside JSON strings): $("name")
        s = s.replace(f'$(\\"{old}\\")', f'$(\\"{new}\\")')
        # escaped single-quotes form: $('name')
        s = s.replace(f"$(\\'{old}\\')", f"$(\\'{new}\\')")
        # unescaped forms
        s = s.replace(f'$("{old}")', f'$("{new}")')
        s = s.replace(f"$('{old}')", f"$('{new}')")

    return json.loads(s)


def load_workflow(input_file):
    """Load and validate the workflow JSON file."""
    if not input_file.lower().endswith(".json"):
        print("❌ Error: Input file must have a .json extension")
        sys.exit(1)

    with open(input_file, "r", encoding="utf-8") as f:
        return json.load(f)


def build_parent_map(workflow):
    """Create a reverse connection map: child node -> parent node."""
    parent_map = {}
    for src, outputs in workflow.get("connections", {}).items():
        for targets in outputs.values():
            for target_list in targets:
                for target in target_list:
                    parent_map.setdefault(target["node"], src)
    return parent_map


def identify_nodes_to_rename(workflow, parent_map):
    """Identify nodes that need to be prefixed:
    - parents of nodes that use relative $json references
    - nodes directly referenced by name in any parameters"""
    nodes_to_rename = set()
    existing = {node["name"] for node in workflow.get("nodes", [])}

    for node in workflow.get("nodes", []):
        s = json.dumps(node.get("parameters", {}))

        if re.search(r"\$(?:input\.item\.)?json", s):
            parent = parent_map.get(node["name"])
            if parent:
                nodes_to_rename.add(parent)

        for ref in re.findall(r'\$\(\\?["\']([^"\'\\]+)\\?["\']\)', s):
            if ref in existing:
                nodes_to_rename.add(ref)

    return nodes_to_rename


def prepare_rename_map(nodes_to_rename, prefix):
    """Build old->new name map, skipping nodes already prefixed."""
    return {
        name: f"{prefix} {name}" if not name.startswith(f"{prefix} ") else name
        for name in nodes_to_rename
    }


def check_duplicate_names(workflow, renamed_map):
    """Remove renames that would collide with existing node names."""
    existing = {node["name"] for node in workflow.get("nodes", [])}
    conflicts = {
        old: new for old, new in renamed_map.items() if new != old and new in existing
    }

    if conflicts:
        print("⚠️  Warning: Skipping renames due to existing node names:")
        for old, new in conflicts.items():
            print(f"    - Cannot rename '{old}' to '{new}' (name already exists)")
            del renamed_map[old]

    return renamed_map


def update_node_parameters(workflow, parent_map, renamed_map):
    """Apply relative and named reference replacements to all node parameters."""
    modifications_count = 0
    for node in workflow.get("nodes", []):
        if "parameters" not in node:
            continue

        old = json.dumps(node["parameters"])
        parent = parent_map.get(node["name"])

        if parent and parent in renamed_map:
            node["parameters"] = replace_params(node["parameters"], renamed_map[parent])

        node["parameters"] = replace_named_references(node["parameters"], renamed_map)

        if old != json.dumps(node["parameters"]):
            modifications_count += 1

    return modifications_count


def update_node_names(workflow, renamed_map):
    """Rename nodes in-place using the renamed_map."""
    for node in workflow.get("nodes", []):
        node["name"] = renamed_map.get(node["name"], node["name"])


def update_connections(workflow, renamed_map):
    """Rewrite the connections map with updated node names."""
    r = renamed_map.get
    workflow["connections"] = {
        r(src, src): {
            out_type: [
                [{**t, "node": r(t["node"], t["node"])} for t in tlist]
                for tlist in targets
            ]
            for out_type, targets in outputs.items()
        }
        for src, outputs in workflow.get("connections", {}).items()
    }


def save_workflow(workflow, output_file):
    """Save the processed workflow to a JSON file."""
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(workflow, f, indent=2, ensure_ascii=False)


def print_results(output_file, modifications_count, renamed_map, prefix):
    """Print the processing results."""
    print(f"Success! Saved to: '{output_file}'")
    print(f"Nodes updated with absolute references: {modifications_count}")
    print(f"Nodes renamed with {prefix} prefix: {len(renamed_map)}")
    for old, new in sorted(renamed_map.items()):
        print(f"    - {old} -> {new}")


def process_workflow(input_file, prefix="[ABS]", output_file=None):
    """Main workflow processing function."""
    if output_file is None:
        output_file = input_file[:-5] + ".abs.json"

    try:
        workflow = load_workflow(input_file)
        parent_map = build_parent_map(workflow)
        nodes_to_rename = identify_nodes_to_rename(workflow, parent_map)
        renamed_map = prepare_rename_map(nodes_to_rename, prefix)
        renamed_map = check_duplicate_names(workflow, renamed_map)

        modifications_count = update_node_parameters(workflow, parent_map, renamed_map)
        update_node_names(workflow, renamed_map)
        update_connections(workflow, renamed_map)

        save_workflow(workflow, output_file)
        print_results(output_file, modifications_count, renamed_map, prefix)

    except Exception as e:
        print(f"❌ An error occurred: {e}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Convert n8n workflow relative references to absolute references."
    )
    parser.add_argument("input_file", help="Path to the n8n workflow JSON file")
    parser.add_argument(
        "--prefix",
        default="[ABS]",
        help="Prefix to add to node names (default: '[ABS]')",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output JSON file path (default: input_file with .abs.json extension)",
    )

    args = parser.parse_args()
    process_workflow(args.input_file, args.prefix, args.output)
