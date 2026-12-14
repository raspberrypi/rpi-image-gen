from __future__ import annotations

import argparse
import json
import os
from collections import OrderedDict
from typing import List, Optional, Dict, Tuple

import yaml

from layer_manager import LayerManager
from env_types import EnvVariable, VariableResolver, XEnv
from env_resolver import (
    load_env_file,
    write_env_file,
    LazyEnvResolver,
    AnchorRegistry,
)
from logger import LogConfig, log_error, log_info, log_warning
from validators import parse_validator


def Pipeline_register_parser(subparsers, root=None):
    if root:
        default_paths = f'layer={root}/layer:device={root}/device:image={root}/image'
    else:
        default_paths = 'layer=./layer:device=./device:image=./image'
    help_text = 'Colon-separated search paths for layers (use tag=/path to name each root)'

    parser = subparsers.add_parser(
        "pipeline",
        help="Apply layers then resolve env/anchors in one step",
    )
    parser.add_argument("--env-in", help="Env file produced by 'ig config --write-to'")
    parser.add_argument("--layers", nargs="+", help="Layers to apply (names)")
    parser.add_argument("--path", "-p", default=default_paths, help=help_text)
    parser.add_argument("--env-out", required=True, help="Write fully resolved env (anchors expanded)")
    parser.add_argument("--plan-out", help="Write layer build plan to this file")
    parser.set_defaults(func=_pipeline_main)


def _pipeline_main(args):
    search_paths = [p.strip() for p in args.path.split(':') if p.strip()]

    if not args.env_in or not args.layers:
        print("Error: --env-in and --layers are required")
        raise SystemExit(1)

    LogConfig.set_verbose(True)

    assignments: OrderedDict[str, str] = load_env_file(args.env_in)

    # Extract trait overrides before seeding the environment - this is a
    # reserved key, not an IGconf_* variable, and must not enter os.environ.
    trait_overrides_raw = assignments.pop('_IG_TRAIT_OVERRIDES', None)
    if trait_overrides_raw:
        try:
            trait_overrides = json.loads(trait_overrides_raw)
        except json.JSONDecodeError as exc:
            log_error(f"malformed _IG_TRAIT_OVERRIDES in env file: {exc}")
            raise SystemExit(1)
    else:
        trait_overrides = {}

    # Seed environment with incoming assignments, but do not override any
    # pre-existing values (e.g., CLI overrides passed through the wrapper).
    for key, value in assignments.items():
        if key in os.environ:
            # Preserve the existing override and reflect it in assignments so it
            # participates in downstream resolution/validation.
            assignments[key] = os.environ[key]
        else:
            os.environ[key] = value

    # Trait search dirs: IGROOT first, then SRCROOT, deduped by realpath -
    # mirrors config_loader.py's _show_trait dir-assembly convention.
    igroot = os.environ.get('IGROOT', '')
    srcroot = os.environ.get('SRCROOT', '')
    seen_trait_dirs = set()
    trait_dirs = []
    for root in filter(None, [igroot, srcroot]):
        d = os.path.join(root, 'trait')
        r = os.path.realpath(d)
        if r not in seen_trait_dirs:
            seen_trait_dirs.add(r)
            trait_dirs.append(d)

    try:
        manager = LayerManager(search_paths, ['*.yaml'], fail_on_lint=True,
                                trait_dirs=trait_dirs, trait_overrides=trait_overrides)
    except ValueError as exc:
        log_error(f"{exc}")
        raise SystemExit(1)

    resolved_layers: List[str] = []
    for layer_id in args.layers:
        try:
            layer_name = manager.resolve_layer_name(layer_id)
        except ValueError as exc:
            raise SystemExit(str(exc))

        if not layer_name:
            raise SystemExit(f"Layer '{layer_id}' not found")
        resolved_layers.append(layer_name)

    try:
        build_order = manager.get_build_order(resolved_layers)
    except ValueError as exc:
        log_error(f"{exc}")
        raise SystemExit(1)

    for layer_name in build_order:
        info = manager.get_layer_info(layer_name)
        if info['status'] != 'active':
            desc = f": {info['status_desc']}" if info['status_desc'] else ""
            log_warning(f"layer {layer_name} {info['version']} is {info['status']}{desc}")

    try:
        manager.run_generators_for_layers(build_order)
    except ValueError as exc:
        log_error(f"{exc}")
        raise SystemExit(1)

    if not _validate_layers(manager, build_order):
        raise SystemExit(1)

    # Inject X-Env-Layer-Sets values before variable resolution so they
    # are visible to triggers, conflicts, and downstream layers.
    layer_sets = _collect_layer_sets(manager, build_order)
    for key, (value, source_layer) in layer_sets.items():
        os.environ[key] = value
        assignments[key] = value
        _log_env_action("LSET", key, value, source_layer)

    try:
        applied_values = _apply_layers(manager, build_order)
    except ValueError as exc:
        log_error(f"{exc}")
        raise SystemExit(1)
    for var_name, value in applied_values.items():
        assignments[var_name] = value

    _log_providers(manager, build_order)

    if args.plan_out:
        _write_layer_plan(args.plan_out, build_order, manager)

    layer_anchor_map = _build_anchor_map_from_layers(manager, build_order)
    source_anchors = layer_anchor_map or {}

    # Always inject IGROOT/SRCROOT so downstream tooling can remap paths
    _inject_root_anchors(source_anchors, assignments)

    # Load all anchors
    registry_final = AnchorRegistry(source_anchors)

    # Resolve now
    from env_resolver import (
            AssignmentError,
            CircularReferenceError,
            UndefinedVariableError,
            )
    resolver_final = LazyEnvResolver(assignments, anchor_registry=registry_final, preserve_anchors=False)
    try:
        final_values = resolver_final.resolve_all()
    except AssignmentError as e:
        raise SystemExit(f"Variable resolution failed: {e}")
    except UndefinedVariableError as e:
        raise SystemExit(f"Undefined variable: {e}")
    except CircularReferenceError as e:
        raise SystemExit(f"Circular reference: {e}")

    # Validate after anchor expansion so path validators see fully resolved values
    os.environ.update(final_values)
    if not _validate_resolved(manager, build_order):
        log_error("Error: Validation failed for target layers")
        raise SystemExit(1)

    # Write out
    write_env_file(args.env_out, assignments, final_values)


def _inject_root_anchors(anchor_map: Dict[str, Dict[str, Optional[str]]], env_assignments: Dict[str, str]) -> None:
    for root_var in ("IGROOT", "SRCROOT"):
        value = env_assignments.get(root_var)
        if value:
            anchor_map.setdefault(f"@{root_var}", {"var": root_var, "value": value})


def _log_providers(manager: LayerManager, build_order: List[str]) -> None:
    build_set = set(build_order)
    index = {t: l for t, l in manager.provider_index.items()
             if l in build_set or l in ('_config_', '(derived)')}
    if not index:
        return
    col = max(len(t) for t in index) + 2
    log_info("PROVIDERS")
    for token in sorted(index):
        layer = '(config)' if index[token] == '_config_' else index[token]
        value = manager.trait_values.get(token)
        suffix = f"  = {value}" if value not in (None, "y") else ""
        log_info(f"  {token:<{col}}{layer}{suffix}")


def _write_layer_plan(path: str, build_order: List[str], manager: LayerManager) -> None:
    # JSON. layers holds one entry per layer, in build order: the fields the
    # engine derives, then the layer's X-Env-Layer-* fields as the engine
    # uses them, defaults applied, whether declared or not.
    # workdir is a WORKROOT: tag, not ${WORKDIR}'s "${@WORKROOT}/..." anchor
    # form - @WORKROOT may need real shell evaluation this process can't do;
    # bash resolves the tag via map_path, same as DEVICE_ASSET/IMAGE_ASSET.
    # hookpath goes ahead of PATH for the layer's own hooks: its self
    # executables, then the consumer executables of the layers it directly
    # requires, a later dependency's first.
    try:
        build_gnu_type = os.environ["DEB_BUILD_GNU_TYPE"]
        layers = []
        for layer in build_order:
            key = manager._resolve_key(layer)
            info = manager.get_layer_info(layer)
            resolved = manager.layer_files.get(key, "")
            deps = manager.get_resolved_dependencies(layer)
            hookpath = []
            for owner, sub in [(key, "self")] + [(dep, "consumer") for dep in reversed(deps)]:
                dotd = f"{manager._layer_stempath(layer, key=owner)}.d"
                for machine in (f"host/{build_gnu_type}", "host"):
                    candidate = f"{dotd}/{sub}/{machine}/bin"
                    if os.path.isdir(candidate):
                        hookpath.append(candidate)
            metadata = {
                XEnv.layer_name(): info["name"],
                XEnv.layer_version(): info["version"],
                XEnv.layer_description(): info["description"],
                XEnv.layer_category(): info["category"],
                XEnv.layer_type(): info["type"],
                XEnv.layer_status(): info["status"],
                XEnv.layer_status_desc(): info["status_desc"],
                XEnv.layer_requires(): [
                    {"name": name, "version": version}
                    for name, version in manager.get_resolved_dependencies(layer)
                ],
            }
            layers.append({
                "source": manager.layer_source_files.get(key, ""),
                "stempath": str(manager._layer_stempath(layer, key)),
                "resolved": resolved,
                "workdir": f"WORKROOT:{info['workdir_suffix']}",
                "uuid": info["uuid"],
                "mmdebstrap": _has_mmdebstrap(resolved),
                "hookpath": hookpath,
                "metadata": metadata,
            })
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"layers": layers}, handle, indent=2)
            handle.write("\n")
        print(f"Layer plan written to: {path}")
    except Exception as exc:
        print(f"Error writing layer plan to {path}: {exc}")
        raise SystemExit(1)


def _has_mmdebstrap(resolved: str) -> bool:
    # Whether a layer contributes its own config to the bdebstrap chain
    if not resolved:
        return False
    try:
        with open(resolved, "rb") as handle:
            data = yaml.safe_load(handle)
    except Exception as exc:
        raise ValueError(f"{resolved}: {exc}") from exc
    return isinstance(data, dict) and bool(data.get("mmdebstrap"))


def _build_anchor_map_from_layers(manager: LayerManager, layers: List[str]) -> Dict[str, Dict[str, Optional[str]]]:
    anchor_bindings: Dict[str, str] = {}
    for layer in layers:
        meta = manager.layers.get(manager._resolve_key(layer))
        if not meta:
            continue
        for env_var in meta._container.variables.values():
            if getattr(env_var, "anchor_name", None):
                anchor_bindings.setdefault(env_var.anchor_name, env_var.name)
    return {anchor: {"var": var_name} for anchor, var_name in anchor_bindings.items()}


def _collect_layer_sets(manager: LayerManager, build_order: List[str]) -> OrderedDict[str, Tuple[str, str]]:
    """Collect X-Env-Layer-Sets values from all layers in build order.
    Later layers override earlier ones for the same key. """
    collected: OrderedDict[str, Tuple[str, str]] = OrderedDict()
    for layer_name in build_order:
        meta = manager.layers.get(manager._resolve_key(layer_name))
        if not meta:
            continue
        layer = meta._container.layer
        if layer and layer.sets:
            for key, value in layer.sets.items():
                collected[key] = (value, layer_name)
    return collected


def _collect_variable_definitions(manager: LayerManager, build_order: List[str]) -> Dict[str, List[EnvVariable]]:
    variable_definitions: Dict[str, List[EnvVariable]] = {}
    for position, layer_name in enumerate(build_order):
        meta = manager.layers.get(manager._resolve_key(layer_name))
        if not meta:
            continue
        for var_name, env_var in meta._container.variables.items():
            var_with_position = EnvVariable(
                name=env_var.name,
                value=env_var.value,
                description=env_var.description,
                required=env_var.required,
                validator=env_var.validator,
                validation_rule=getattr(env_var, "validation_rule", ""),
                set_policy=env_var.set_policy,
                source_layer=layer_name,
                position=position,
                anchor_name=env_var.anchor_name,
                triggers=getattr(env_var, "triggers", []),
                conflicts=getattr(env_var, "conflicts", []),
            )
            variable_definitions.setdefault(var_name, []).append(var_with_position)
    return variable_definitions


def _apply_layers(
    manager: LayerManager,
    build_order: List[str],
) -> OrderedDict[str, str]:
    variable_definitions = _collect_variable_definitions(manager, build_order)
    resolver = VariableResolver()
    resolved_variables = resolver.resolve(variable_definitions, manager.provider_index, set(build_order))

    applied: "OrderedDict[str, str]" = OrderedDict()
    ordered_vars = sorted(resolved_variables.values(), key=lambda env_var: env_var.position)

    for env_var in ordered_vars:
        var_name = env_var.name
        value = env_var.value
        policy = env_var.set_policy
        layer_name = env_var.source_layer

        if policy == "force":
            os.environ[var_name] = value
            applied[var_name] = value
            _log_env_action("FORCE", var_name, value, layer_name)
        elif policy == "immediate":
            if var_name not in os.environ:
                os.environ[var_name] = value
                applied[var_name] = value
                _log_env_action("SET", var_name, value, layer_name)
            else:
                _log_env_action("SKIP", var_name, None, layer_name, reason=" (already set)")
        elif policy == "lazy":
            if var_name not in os.environ:
                os.environ[var_name] = value
                applied[var_name] = value
                _log_env_action("LAZY", var_name, value, layer_name)
            else:
                _log_env_action("SKIP", var_name, None, layer_name, reason=" (already set)")
        elif policy == "already_set":
            _log_env_action("SKIP", var_name, None, layer_name, reason=" (already set)")
        elif policy == "skip":
            _log_env_action("SKIP", var_name, None, layer_name, reason=" (Set: false/skip)")

    if applied:
        print("Environment variables applied successfully")
    return applied


def _validate_layers(manager: LayerManager, layer_names: List[str]) -> bool:
    for layer_name in layer_names:
        if layer_name not in manager._name_to_versions:
            print(f"Layer '{layer_name}' not found")
            return False
        if not hasattr(manager, "validate_layer"):
            raise AttributeError("LayerManager.validate_layer is required for pipeline validation")
        if not manager.validate_layer(layer_name, silent=False):
            return False
    return True


def _is_var_effectively_set(env_var: EnvVariable, current: Optional[str]) -> bool:
    """Return True if variable should be considered set for conflict checks."""
    if getattr(env_var, "set_policy", None) == "skip":
        return current not in (None, "")
    return (current if current is not None else env_var.value) not in (None, "")


def _effective_var_value(env_var: EnvVariable, current: Optional[str]) -> str:
    """Use current env value when provided; otherwise use resolved default value."""
    if current is not None:
        return str(current)
    return str(env_var.value)


def _validate_resolved(manager: LayerManager, build_order: List[str]) -> bool:
    """Validate each variable against the definition that won resolution."""
    variable_definitions = _collect_variable_definitions(manager, build_order)
    resolver = VariableResolver()
    selected: Dict[str, EnvVariable] = {}
    ok = True

    # Validate layer-required external vars (X-Env-VarRequires) in pipeline mode.
    for layer_name in build_order:
        meta = manager.layers.get(manager._resolve_key(layer_name))
        if not meta:
            continue
        required_vars = list(getattr(meta._container, "required_vars", []) or [])
        if not required_vars:
            continue
        required_valid_rules = str(meta._container.raw_metadata.get(XEnv.var_requires_valid(), "") or "")
        valid_rules = [r.strip() for r in required_valid_rules.split(",")] if required_valid_rules.strip() else []

        for idx, req_var in enumerate(required_vars):
            current = os.environ.get(req_var)
            if current is None:
                log_error(f"[FAIL] {req_var} - REQUIRED but not set (layer: {layer_name})")
                ok = False
                continue

            valid_rule = valid_rules[idx] if idx < len(valid_rules) else ""
            if not valid_rule:
                continue

            try:
                validator = parse_validator(valid_rule)
            except Exception:
                log_error(f"[FAIL] {req_var}={current} (invalid rule '{valid_rule}', layer: {layer_name})")
                ok = False
                continue

            errors = validator.validate(current)
            if errors:
                reason = "; ".join(errors)
                log_error(f"[FAIL] {req_var}={current} (invalid value, reason: {reason}, layer: {layer_name})")
                ok = False

    for var_name in sorted(variable_definitions.keys()):
        definitions = variable_definitions[var_name]
        previous_value = os.environ.get(var_name)
        had_value = var_name in os.environ
        if had_value:
            del os.environ[var_name]
        try:
            # Pick the winning metadata definition independent of current env value.
            env_var = resolver._resolve_single_variable(var_name, definitions)
        finally:
            if had_value:
                os.environ[var_name] = previous_value

        if env_var is None:
            continue

        selected[var_name] = env_var
        current = os.environ.get(env_var.name)
        if env_var.required and (current is None or current == ""):
            log_error(f"[FAIL] {env_var.name} - REQUIRED but not set (layer: {env_var.source_layer})")
            ok = False
        elif current is not None and env_var.validator:
            errors = env_var.validate_value(current)
            if errors:
                reason = "; ".join(errors)
                log_error(
                    f"[FAIL] {env_var.name}={current} (invalid value, reason: {reason}, layer: {env_var.source_layer})"
                )
                ok = False

    # Include trigger-injected variables so their required/validator checks are
    # not silently skipped. resolver.resolve() runs the full trigger loop,
    # including has()-gated triggers evaluated against provider_index.
    trigger_resolved = resolver.resolve(variable_definitions, manager.provider_index, set(build_order))
    for var_name, env_var in trigger_resolved.items():
        if var_name in selected:
            continue
        selected[var_name] = env_var
        current = os.environ.get(env_var.name)
        if env_var.required and (current is None or current == ""):
            log_error(f"[FAIL] {env_var.name} - REQUIRED but not set (layer: {env_var.source_layer})")
            ok = False
        elif current is not None and env_var.validator:
            errors = env_var.validate_value(current)
            if errors:
                reason = "; ".join(errors)
                log_error(
                    f"[FAIL] {env_var.name}={current} (invalid value, reason: {reason}, layer: {env_var.source_layer})"
                )
                ok = False

    # Validate conflict expressions against resolved variable values.
    import conditions as _cond

    variables: Dict[str, str] = {}
    for name, env_var in selected.items():
        if getattr(env_var, "set_policy", None) == "skip":
            variables[name] = str(os.environ.get(name, ""))
        else:
            variables[name] = _effective_var_value(env_var, os.environ.get(name))
    for k, v in os.environ.items():
        if k not in variables:
            variables[k] = v

    seen_exprs: set = set()
    for var_name, env_var in selected.items():
        for expr in (getattr(env_var, "conflicts", None) or []):
            if expr in seen_exprs:
                continue
            seen_exprs.add(expr)
            try:
                fired = _cond.evaluate(expr, variables, manager.provider_index, set(build_order))
            except ValueError:
                continue
            if fired:
                log_error(f"[FAIL] Conflict: {expr}")
                ok = False
    return ok


def _log_env_action(
    tag: str,
    var_name: str,
    value: Optional[str],
    layer_name: str,
    *,
    reason: str = "",
) -> None:
    if not LogConfig.verbose:
        return
    if value is None:
        log_info(f"  [{tag}]  {var_name}{reason} (layer: {layer_name})")
    else:
        log_info(f"  [{tag}]  {var_name}={value}{reason} (layer: {layer_name})")

