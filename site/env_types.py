import re
import shlex
import uuid
from dataclasses import dataclass
from typing import List, Optional, Dict, Any, Set, Tuple
from validators import BaseValidator, BooleanValidator, parse_validator

# Namespace for a layer's UUID: uuid5 of (name, version), reproducible.
_LAYER_UUID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, "rpi-image-gen.layer")


def _layer_uuid(name: str, version: str) -> str:
    """Reproducible per-(name, version) UUID; shared by ${UUID} and EnvLayer.uuid."""
    return str(uuid.uuid5(_LAYER_UUID_NAMESPACE, f"{name}:{version}")) if name else ""


def _layer_workdir_suffix(name: str, version: str) -> str:
    """Per-layer path suffix beneath @WORKROOT (no anchor prefix) - what the
    plan needs, since @WORKROOT may require real shell evaluation this
    engine can't do. name-version is unambiguous: version is validated
    elsewhere to strict major.minor.patch, so it never contains '-'."""
    return f"build/layer/{name}-{version}" if name else ""


def _layer_workdir(name: str, version: str) -> str:
    """Per-(name, version) work directory template, anchored to @WORKROOT;
    shared by ${WORKDIR} and EnvLayer.workdir."""
    suffix = _layer_workdir_suffix(name, version)
    return f"${{@WORKROOT}}/{suffix}" if suffix else ""


# X-Env field helpers
class XEnv:
    """Helper for constructing X-Env field names consistently."""

    VAR_PREFIX = "X-Env-Var-"
    LAYER_PREFIX = "X-Env-Layer-"

    # === VARIABLE FIELD METHODS ===

    @classmethod
    def var_base(cls, name: str) -> str:
        """Build base variable field name: X-Env-Var-{name}"""
        return f"{cls.VAR_PREFIX}{name.upper()}"

    @classmethod
    def var_desc(cls, name: str) -> str:
        """Build description field name: X-Env-Var-{name}-Desc"""
        return f"{cls.VAR_PREFIX}{name.upper()}-Desc"

    @classmethod
    def var_required(cls, name: str) -> str:
        """Build required field name: X-Env-Var-{name}-Required"""
        return f"{cls.VAR_PREFIX}{name.upper()}-Required"

    @classmethod
    def var_valid(cls, name: str) -> str:
        """Build validation field name: X-Env-Var-{name}-Valid"""
        return f"{cls.VAR_PREFIX}{name.upper()}-Valid"

    @classmethod
    def var_set(cls, name: str) -> str:
        """Build set policy field name: X-Env-Var-{name}-Set"""
        return f"{cls.VAR_PREFIX}{name.upper()}-Set"

    @classmethod
    def var_anchor(cls, name: str) -> str:
        """Build anchor field name: X-Env-Var-{name}-Anchor"""
        return f"{cls.VAR_PREFIX}{name.upper()}-Anchor"

    @classmethod
    def var_conflicts(cls, name: str) -> str:
        """Build conflicts field name: X-Env-Var-{name}-Conflicts"""
        return f"{cls.VAR_PREFIX}{name.upper()}-Conflicts"

    # === PATTERN METHODS FOR SUPPORTED_FIELD_PATTERNS ===

    @classmethod
    def var_desc_pattern(cls) -> str:
        """Build description pattern: X-Env-Var-*-Desc"""
        return f"{cls.VAR_PREFIX}*-Desc"

    @classmethod
    def var_required_pattern(cls) -> str:
        """Build required pattern: X-Env-Var-*-Required"""
        return f"{cls.VAR_PREFIX}*-Required"

    @classmethod
    def var_valid_pattern(cls) -> str:
        """Build validation pattern: X-Env-Var-*-Valid"""
        return f"{cls.VAR_PREFIX}*-Valid"

    @classmethod
    def var_set_pattern(cls) -> str:
        """Build set policy pattern: X-Env-Var-*-Set"""
        return f"{cls.VAR_PREFIX}*-Set"

    @classmethod
    def var_anchor_pattern(cls) -> str:
        """Build anchor field pattern: X-Env-Var-*-Anchor"""
        return f"{cls.VAR_PREFIX}*-Anchor"

    @classmethod
    def var_conflicts_pattern(cls) -> str:
        """Build conflicts field pattern: X-Env-Var-*-Conflicts"""
        return f"{cls.VAR_PREFIX}*-Conflicts"

    @classmethod
    def var_prefix(cls) -> str:
        """Build variable prefix field: X-Env-VarPrefix"""
        return "X-Env-VarPrefix"

    @classmethod
    def var_requires(cls) -> str:
        """Build variable requirements field: X-Env-VarRequires"""
        return "X-Env-VarRequires"

    @classmethod
    def var_optional(cls) -> str:
        """Build variable optional field: X-Env-VarOptional"""
        return "X-Env-VarOptional"

    @classmethod
    def var_requires_valid(cls) -> str:
        """Build variable requirements validation field: X-Env-VarRequires-Valid"""
        return "X-Env-VarRequires-Valid"

    @classmethod
    def var_optional_valid(cls) -> str:
        """Build variable optional validation field: X-Env-VarOptional-Valid"""
        return "X-Env-VarOptional-Valid"

    @classmethod
    def is_var_field(cls, field_name: str) -> bool:
        """Check if field name is an X-Env-Var field."""
        return field_name.startswith(cls.VAR_PREFIX)

    @classmethod
    def is_base_var_field(cls, field_name: str) -> bool:
        """Check if field name is a base variable definition (no attribute suffix)."""
        if not cls.is_var_field(field_name):
            return False
        var_part = field_name[len(cls.VAR_PREFIX):]
        return '-' not in var_part

    @classmethod
    def extract_var_name(cls, field_name: str) -> Optional[str]:
        """Extract variable name from field name. Returns None if not a var field."""
        if not cls.is_var_field(field_name):
            return None
        return field_name[len(cls.VAR_PREFIX):]

    @classmethod
    def extract_base_var_name(cls, field_name: str) -> Optional[str]:
        """Extract base variable name from any X-Env-Var field (base or attribute)."""
        if not cls.is_var_field(field_name):
            return None
        var_part = field_name[len(cls.VAR_PREFIX):]

        # If it's a base field, return as-is
        if '-' not in var_part:
            return var_part

        # If it's an attribute field, extract the base part
        return var_part.split('-')[0]

    @classmethod
    def parse_var_field(cls, field_name: str) -> Optional[Tuple[str, Optional[str]]]:
        """
        Parse a var field into (base_name, attribute_suffix).

        Returns:
            - For base fields: (var_name, None)
            - For attribute fields: (var_name, suffix)
            - For non-var fields: None
        """
        if not cls.is_var_field(field_name):
            return None

        var_part = field_name[len(cls.VAR_PREFIX):]

        if '-' not in var_part:
            # Base variable field
            return (var_part, None)

        # Attribute field - split on first dash
        parts = var_part.split('-', 1)
        if len(parts) == 2:
            return (parts[0], f"-{parts[1]}")

        return (var_part, None)

    # === LAYER FIELD METHODS ===

    @classmethod
    def layer_name(cls) -> str:
        """Build layer name field: X-Env-Layer-Name"""
        return f"{cls.LAYER_PREFIX}Name"

    @classmethod
    def layer_description(cls) -> str:
        """Build layer description field: X-Env-Layer-Desc"""
        return f"{cls.LAYER_PREFIX}Desc"

    @classmethod
    def layer_version(cls) -> str:
        """Build layer version field: X-Env-Layer-Version"""
        return f"{cls.LAYER_PREFIX}Version"

    @classmethod
    def layer_category(cls) -> str:
        """Build layer category field: X-Env-Layer-Category"""
        return f"{cls.LAYER_PREFIX}Category"

    @classmethod
    def layer_requires(cls) -> str:
        """Build layer requires field: X-Env-Layer-Requires"""
        return f"{cls.LAYER_PREFIX}Requires"

    @classmethod
    def layer_provides(cls) -> str:
        """Build layer provides field: X-Env-Layer-Provides"""
        return f"{cls.LAYER_PREFIX}Provides"

    @classmethod
    def layer_type(cls) -> str:
        """Build layer type field: X-Env-Layer-Type"""
        return f"{cls.LAYER_PREFIX}Type"

    @classmethod
    def layer_generator(cls) -> str:
        """Build layer generator field: X-Env-Layer-Generator"""
        return f"{cls.LAYER_PREFIX}Generator"

    @classmethod
    def layer_requires_provider(cls) -> str:
        """Build layer requires provider field: X-Env-Layer-RequiresProvider"""
        return f"{cls.LAYER_PREFIX}RequiresProvider"

    @classmethod
    def layer_after_provider(cls) -> str:
        """Build layer after-provider field: X-Env-Layer-AfterProvider"""
        return f"{cls.LAYER_PREFIX}AfterProvider"

    @classmethod
    def layer_conflicts(cls) -> str:
        """Build layer conflicts field: X-Env-Layer-Conflicts"""
        return f"{cls.LAYER_PREFIX}Conflicts"

    @classmethod
    def layer_sets(cls) -> str:
        """Build layer sets field: X-Env-Layer-Sets"""
        return f"{cls.LAYER_PREFIX}Sets"

    @classmethod
    def layer_status(cls) -> str:
        """Build layer status field: X-Env-Layer-Status"""
        return f"{cls.LAYER_PREFIX}Status"

    @classmethod
    def layer_status_desc(cls) -> str:
        """Build layer status description field: X-Env-Layer-Status-Desc"""
        return f"{cls.LAYER_PREFIX}Status-Desc"

    @classmethod
    def is_layer_field(cls, field_name: str) -> bool:
        """Check if field name is an X-Env-Layer field."""
        return field_name.startswith(cls.LAYER_PREFIX)

    # === TRAIT FIELD METHODS ===
    # One stanza per file (like layers), with the token's local name folded
    # into the field key — X-Env-Trait-<local>-Desc etc. — exactly parallel
    # to X-Env-Var-<name>-Desc. Local names are never uppercased (trait
    # tokens stay lowercase), unlike var names.

    TRAIT_PREFIX = "X-Env-Trait-"
    TRAIT_ATTR_SUFFIXES = ('Desc', 'Valid', 'Requires', 'Triggers', 'Include')

    @classmethod
    def trait_base(cls, name: str) -> str:
        """Build trait default-value field: X-Env-Trait-{name} (no suffix,
        like X-Env-Var-{name})"""
        return f"{cls.TRAIT_PREFIX}{name}"

    @classmethod
    def trait_desc(cls, name: str) -> str:
        """Build trait description field: X-Env-Trait-{name}-Desc"""
        return f"{cls.TRAIT_PREFIX}{name}-Desc"

    @classmethod
    def trait_valid(cls, name: str) -> str:
        """Build trait validation-type field: X-Env-Trait-{name}-Valid"""
        return f"{cls.TRAIT_PREFIX}{name}-Valid"

    @classmethod
    def trait_requires(cls, name: str) -> str:
        """Build trait requires field: X-Env-Trait-{name}-Requires"""
        return f"{cls.TRAIT_PREFIX}{name}-Requires"

    @classmethod
    def trait_triggers(cls, name: str) -> str:
        """Build trait triggers field: X-Env-Trait-{name}-Triggers"""
        return f"{cls.TRAIT_PREFIX}{name}-Triggers"

    @classmethod
    def trait_include(cls, name: str) -> str:
        """Build trait include field: X-Env-Trait-{name}-Include"""
        return f"{cls.TRAIT_PREFIX}{name}-Include"

    # === PATTERN METHODS FOR SUPPORTED_FIELD_PATTERNS ===

    @classmethod
    def trait_desc_pattern(cls) -> str:
        return f"{cls.TRAIT_PREFIX}*-Desc"

    @classmethod
    def trait_valid_pattern(cls) -> str:
        return f"{cls.TRAIT_PREFIX}*-Valid"

    @classmethod
    def trait_requires_pattern(cls) -> str:
        return f"{cls.TRAIT_PREFIX}*-Requires"

    @classmethod
    def trait_triggers_pattern(cls) -> str:
        return f"{cls.TRAIT_PREFIX}*-Triggers"

    @classmethod
    def trait_include_pattern(cls) -> str:
        return f"{cls.TRAIT_PREFIX}*-Include"

    @classmethod
    def is_trait_field(cls, field_name: str) -> bool:
        """Check if field name is an X-Env-Trait field."""
        return field_name.startswith(cls.TRAIT_PREFIX)

    @classmethod
    def parse_trait_field(cls, field_name: str) -> Optional[Tuple[str, str]]:
        """
        Parse a trait field into (local_name, attribute_suffix).

        Suffix-anchored rather than dash-position-anchored: local names can
        contain hyphens (vc-firmware, aes-accel), unlike IGconf var names, so
        "split on first/last dash" doesn't work. Matches against the fixed,
        known suffix set instead. Returns None for anything else, including
        a well-formed-looking field whose suffix isn't recognised (typos) —
        callers treat that as "not a trait attribute field".
        """
        if not cls.is_trait_field(field_name):
            return None
        rest = field_name[len(cls.TRAIT_PREFIX):]
        for suffix in cls.TRAIT_ATTR_SUFFIXES:
            marker = f'-{suffix}'
            if rest.endswith(marker) and len(rest) > len(marker):
                return (rest[:-len(marker)], suffix)
        return None

    @classmethod
    def is_trait_desc_field(cls, field_name: str) -> bool:
        """Check if field name is a trait's -Desc field (the discovery
        anchor for enumerating local names, since Desc is mandatory)."""
        parsed = cls.parse_trait_field(field_name)
        return parsed is not None and parsed[1] == 'Desc'

    @classmethod
    def extract_trait_local_name(cls, field_name: str) -> Optional[str]:
        """Extract the local name from any recognised trait attribute field."""
        parsed = cls.parse_trait_field(field_name)
        return parsed[0] if parsed else None

    @classmethod
    def is_base_trait_field(cls, field_name: str, known_locals) -> bool:
        """True if field_name is <local>'s default-value field. Can't tell
        this apart from a typo'd suffix (X-Env-Trait-x-Bogus) by name alone,
        so the caller passes the local names already discovered via -Desc."""
        if not cls.is_trait_field(field_name) or cls.parse_trait_field(field_name) is not None:
            return False
        return field_name[len(cls.TRAIT_PREFIX):] in known_locals


TRIGGER_DEFAULT_POLICY = "immediate"
ACTION_PARSERS: Dict[str, Any] = {}


def _parse_set_action(args: List[str], var_name: str, line: str) -> Tuple[str, str, str]:
    """
    Parse a 'set' action: TARGET=VALUE [policy=...]
    Returns (target, value, policy)
    """
    if not args:
        raise ValueError(f"Trigger action '{line}' for {var_name} is missing a target")

    target_token = args[0]
    if "=" not in target_token:
        raise ValueError(f"Trigger action '{line}' for {var_name} must start with TARGET=VALUE")

    target, value = target_token.split("=", 1)
    target = target.strip()
    value = value.strip()
    if not target:
        raise ValueError(f"Trigger action for {var_name} is missing target variable name")
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", target):
        raise ValueError(f"Trigger action for {var_name} has invalid target '{target}' (must be POSIX var name)")

    policy = TRIGGER_DEFAULT_POLICY
    for token in args[1:]:
        if token.startswith("policy="):
            policy = EnvVariable._parse_set_policy(token.split("=", 1)[1])
    return target, value, policy


# Register built-in actions
ACTION_PARSERS["set"] = _parse_set_action


def _split_condition_and_action(line: str, var_name: str) -> Tuple[str, str]:
    """
    Split a conditional trigger line 'when=<expr> ACTION ...' into
    (condition_expr, 'ACTION ...').

    Searches from the right so that an action keyword appearing inside a
    list literal in the condition (e.g. IGconf_x in ['a set b']) is
    skipped — the real action keyword is always the rightmost one.
    """
    after_when = line[len("when="):]
    for kw in ACTION_PARSERS:
        marker = f' {kw} '
        if marker in after_when:
            idx = after_when.rindex(marker)
            condition = after_when[:idx].strip()
            if not condition:
                raise ValueError(
                    f"Trigger rule '{line}' for '{var_name}' has empty condition after when="
                )
            return condition, after_when[idx + 1:].strip()
    raise ValueError(
        f"Trigger rule '{line}' for '{var_name}' is missing a recognised action keyword"
    )


@dataclass(frozen=True)
class TriggerRule:
    """Represents a conditional trigger to perform an action."""
    condition: Optional[str]  # None means unconditional
    action: str
    target: str
    value: str
    policy: str = TRIGGER_DEFAULT_POLICY


TRAIT_TOKEN_PATTERN = r'[a-z][a-z0-9]*(?::[a-z][a-z0-9_-]*)+'
# Captures the target token and the raw value separately. The value's syntax
# is NOT validated here - the declaring trait's own type tells us nothing
# about the TARGET's type (Triggers are routinely cross-targeting, eg an SoC
# trait setting a sibling's clock-speed trait), and the target may not even
# be loaded yet at this single-file parse point. That validation happens in
# TraitRegistry, once the whole tree (and therefore every target's own
# validator) is loaded - see _check_trigger_value there.
_TRAIT_TRIGGER_ACTION_RE = re.compile(rf'^set \(({TRAIT_TOKEN_PATTERN})\)=(.+)$')


@dataclass(frozen=True)
class TraitTriggerRule:
    """A single 'when=<condition> set (<token>)=<value>' rule from
    X-Env-Trait-Triggers. Value is checked against the target's own Valid:
    rule (TraitRegistry._check_trigger_value), no further restriction.
    'when=y' means unconditional (the trait equivalent of implies:)."""
    condition: str
    target: str
    value: str


def _parse_trait_triggers(raw: str, trait_name: str) -> List[TraitTriggerRule]:
    """Parse X-Env-Trait-Triggers: one 'when=<condition> set (<token>)=<value>'
    rule per line (DEB822 continuation lines, one physical line per rule).

    Purely syntactic here - the condition's grammar is validated, and the
    action's shape ('set (<token>)=<value>') is checked, but the value
    itself is carried through unvalidated. See TraitRegistry for why."""
    import conditions as _cond

    rules: List[TraitTriggerRule] = []
    for line in (l.strip() for l in str(raw).splitlines()):
        if not line:
            continue
        if not line.startswith("when="):
            raise ValueError(
                f"Trait trigger rule '{line}' for '{trait_name}' must start with 'when='"
            )
        condition, action = _split_condition_and_action(line, trait_name)
        # 'y' is a literal sentinel (unconditional push), not a real
        # expression - the one case resolve() itself special-cases before
        # ever calling conditions.evaluate(). Everything else must be a
        # genuine, syntactically valid condition.
        if condition != 'y':
            _cond.validate(condition)
        match = _TRAIT_TRIGGER_ACTION_RE.match(action)
        if not match:
            raise ValueError(
                f"Trait trigger action '{action}' for '{trait_name}' must be 'set (<token>)=<value>'"
            )
        target, value = match.group(1), match.group(2)
        rules.append(TraitTriggerRule(condition=condition, target=target, value=value))
    return rules


class EnvTrait:
    """Represents a single trait token definition (one local name's
    X-Env-Trait-<local>-* field group within a file's stanza)."""

    def __init__(self, name: str, desc: str = "", valid: str = "bool",
                 validator: Optional[BaseValidator] = None,
                 default: Optional[str] = None,
                 requires: Optional[List[str]] = None,
                 triggers: Optional[List[TraitTriggerRule]] = None,
                 include: Optional[List[str]] = None,
                 source: str = "", position: int = 0):
        self.name = name
        self.desc = desc
        self.valid = valid
        self.validator = validator or BooleanValidator()
        self.default = default
        self.requires = requires or []
        self.triggers = triggers or []
        self.include = include or []
        self.source = source
        self.position = position

    @classmethod
    def from_metadata_fields(cls, local_name: str, metadata_dict: Dict[str, str],
                              source: str = "", position: int = 0) -> 'EnvTrait':
        """Create an EnvTrait for one local name found in a file's fields.

        'local_name' is the raw, as-written field-key fragment — it may be a
        full token (top-level scan) or a relative suffix to be prefixed by
        whichever node's Include pulled this file in. Resolving it to a full
        name and validating the result is the registry's job
        (TraitRegistry), not this parser's — it doesn't know the inherited
        prefix. Caller (MetadataContainer) only invokes this when
        XEnv.trait_desc(local_name) is present, mirroring EnvVariable's base
        field being required to declare a variable.
        """
        desc = metadata_dict.get(XEnv.trait_desc(local_name), "").strip()
        if not desc:
            raise ValueError(f"{source}: trait '{local_name}' must have {XEnv.trait_desc(local_name)}")

        valid = metadata_dict.get(XEnv.trait_valid(local_name), "").strip()
        try:
            validator = parse_validator(valid)
        except ValueError as exc:
            raise ValueError(f"{source}: trait '{local_name}' {XEnv.trait_valid(local_name)}: {exc}") from exc

        # Every trait needs a default, same as X-Env-Var. Bool implicitly
        # defaults to 'n', an empty-ok string type to "" - anything else
        # must declare one via the bare base field.
        default = metadata_dict.get(XEnv.trait_base(local_name))
        if default is None:
            if isinstance(validator, BooleanValidator):
                default = "n"
            elif not validator.validate(""):
                default = ""
            else:
                raise ValueError(
                    f"{source}: trait '{local_name}' is {XEnv.trait_valid(local_name)}: {valid} "
                    f"but has no default value - add {XEnv.trait_base(local_name)}: <value>"
                )
        else:
            errors = validator.validate(default)
            if errors:
                raise ValueError(
                    f"{source}: trait '{local_name}' default value '{default}': {errors[0]} "
                    f"({validator.describe()})"
                )

        requires_raw = metadata_dict.get(XEnv.trait_requires(local_name), "")
        requires = EnvLayer._parse_dependency_list(requires_raw)

        triggers_raw = metadata_dict.get(XEnv.trait_triggers(local_name), "")
        triggers = _parse_trait_triggers(triggers_raw, local_name) if triggers_raw.strip() else []

        # File paths, not dependency tokens - _parse_dependency_list's charset
        # check rejects '/' and '.', so it doesn't fit here.
        include_raw = metadata_dict.get(XEnv.trait_include(local_name), "")
        include = [i.strip() for i in include_raw.split(',') if i.strip()]

        return cls(
            name=local_name, desc=desc, valid=valid, validator=validator, default=default,
            requires=requires, triggers=triggers, include=include,
            source=source, position=position,
        )


class EnvVariable:
    """Represents an environment variable with its metadata and validation rules."""

    def __init__(self, name: str, value: str = "", description: str = "",
                 required: bool = False, validator: Optional[BaseValidator] = None,
                 validation_rule: str = "", set_policy: str = "immediate",
                 source_layer: str = "", position: int = 0,
                 anchor_name: Optional[str] = None,
                 triggers: Optional[List[TriggerRule]] = None,
                 conflicts: Optional[List[str]] = None):
        self.name = name
        self.value = value
        self.description = description
        self.required = required
        self.validator = validator
        self.validation_rule = validation_rule  # Original validation rule string
        self.set_policy = set_policy  # immediate, lazy, force, skip
        self.source_layer = source_layer  # Layer that defined this variable
        self.position = position  # Order within dependency processing
        self.anchor_name = anchor_name
        self.triggers: List[TriggerRule] = triggers or []
        self.conflicts: List[str] = conflicts or []

    @classmethod
    def from_metadata_fields(cls, var_name: str, metadata_dict: Dict[str, str],
                           prefix: str = "", source_layer: str = "", position: int = 0) -> 'EnvVariable':
        """Create an EnvVariable from metadata fields."""

        def _get_metadata_value(key: str, default: str = "") -> str:
            if key in metadata_dict:
                return metadata_dict[key]
            key_lower = key.lower()
            for actual_key, actual_value in metadata_dict.items():
                if actual_key.lower() == key_lower:
                    return actual_value
            return default
        # Extract the base variable name (without X-Env-Var- prefix)
        base_name = var_name.upper()

        # Get the basic variable definition
        var_key = XEnv.var_base(base_name)
        value = _get_metadata_value(var_key, "")

        # Get additional attributes
        desc_key = XEnv.var_desc(base_name)
        description = _get_metadata_value(desc_key, "")

        required_key = XEnv.var_required(base_name)
        required_str = _get_metadata_value(required_key, "false")
        required = required_str.lower() in ("true", "1", "yes", "y")

        valid_key = XEnv.var_valid(base_name)
        valid_rule = _get_metadata_value(valid_key, "")
        validator = None
        if valid_rule:
            try:
                validator = parse_validator(valid_rule)
            except ValueError as e:
                raise ValueError(f"Invalid validation rule '{valid_rule}' for variable {var_name}: {e}")

        set_key = XEnv.var_set(base_name)
        set_raw = _get_metadata_value(set_key, "immediate")
        set_policy = cls._parse_set_policy(set_raw)

        anchor_key = XEnv.var_anchor(base_name)
        anchor_name = _get_metadata_value(anchor_key, "").strip()
        if anchor_name and not anchor_name.startswith("@"):
            raise ValueError(
                f"Invalid anchor '{anchor_name}' for variable {var_name}: anchors must start with '@'"
            )
        anchor_name = anchor_name or None

        triggers_key = f"{XEnv.var_base(base_name)}-Triggers"
        triggers_raw = _get_metadata_value(triggers_key, "")
        triggers: List[TriggerRule] = []
        if triggers_raw and isinstance(triggers_raw, str):
            triggers = cls._parse_trigger_rules(triggers_raw, var_name)

        # Calculate full variable name
        full_name = f"IGconf_{prefix}_{var_name.lower()}" if prefix else var_name

        conflicts_key = XEnv.var_conflicts(base_name)
        conflicts_raw = _get_metadata_value(conflicts_key, "")
        conflicts: List[str] = []
        if conflicts_raw and isinstance(conflicts_raw, str):
            import conditions as _cond
            for line in str(conflicts_raw).splitlines():
                expr = line.strip()
                if not expr:
                    continue
                try:
                    _cond.validate(expr)
                except ValueError as e:
                    raise ValueError(f"Invalid conflict expression for variable '{var_name}': {e}") from e
                conflicts.append(expr)

        return cls(
            name=full_name,
            value=value,
            description=description,
            required=required,
            validator=validator,
            validation_rule=valid_rule,
            set_policy=set_policy,
            source_layer=source_layer,
            position=position,
            anchor_name=anchor_name,
            triggers=triggers,
            conflicts=conflicts,
        )

    @staticmethod
    def _parse_set_policy(value: Optional[str], default: str = "immediate") -> str:
        """Parse Set policy value into canonical form.

        'default' is what an omitted field resolves to — callers with a
        different natural default (e.g. traits defaulting to 'skip') pass
        it explicitly. The value vocabulary and its meaning are unchanged
        either way.
        """
        if value is None:
            return default
        val = str(value).strip().lower()

        if val in ["false", "0", "no", "n"]:
            return "skip"
        elif val == "lazy":
            return "lazy"
        elif val == "force":
            return "force"
        else:  # true, 1, yes, y, immediate, or anything else
            return "immediate"

    @staticmethod
    def _parse_trigger_rules(raw: str, var_name: str) -> List[TriggerRule]:
        """
        Parse trigger rules.
        Syntax (one rule per line):
          - "when=<python-expr> set TARGET=VAL [policy=...]"  # conditional
          - "set TARGET=VAL [policy=...]"                     # unconditional

        The when= expression is a standard Python comparison expression.
        See: https://docs.python.org/3/reference/expressions.html#comparisons
        Variable names must be fully qualified (e.g. IGconf_device_class).
        Comparison values must be quoted strings.
        """
        import conditions as _cond

        rules: List[TriggerRule] = []
        lines = [line.strip() for line in str(raw).splitlines() if line.strip()]

        for line in lines:
            condition: Optional[str] = None

            if line.startswith("when="):
                condition, action_line = _split_condition_and_action(line, var_name)
                _cond.validate(condition)
            else:
                action_line = line

            tokens = shlex.split(action_line)
            if not tokens:
                continue

            action = tokens[0]
            action_args = tokens[1:]

            parser = ACTION_PARSERS.get(action)
            if not parser:
                raise ValueError(f"Invalid trigger action '{action}' for {var_name}")

            if not action_args:
                raise ValueError(f"Trigger rule '{line}' for {var_name} is missing args for '{action}'")

            target, value, policy = parser(action_args, var_name, line)
            rules.append(TriggerRule(condition=condition, action=action, target=target, value=value, policy=policy))
        return rules

    def validate_value(self, value: Optional[str] = None) -> List[str]:
        """Validate a value against this variable's validation rule."""
        if self.validator is None:
            return []  # No validation rule, so it's valid

        test_value = value if value is not None else self.value
        return self.validator.validate(test_value)

    def get_validation_description(self) -> str:
        """Get a human-readable description of the validation rule."""
        if self.validator is None:
            return "No validation rule"
        return self.validator.describe()

    def should_set_in_environment(self) -> bool:
        """Check if this variable should be set in the environment."""
        return self.set_policy != "skip"

    def __repr__(self) -> str:
        return (
            f"EnvVariable(name='{self.name}', value='{self.value}', policy='{self.set_policy}', "
            f"layer='{self.source_layer}', pos={self.position}, anchor={self.anchor_name}, "
            f"triggers={len(self.triggers)}, conflicts={len(self.conflicts)})"
        )


class EnvLayer:
    """Represents a layer with its dependencies and metadata."""

    def __init__(self, name: str, description: str = "", version: str = "1.0.0",
                 category: str = "general", deps: List[str] = None,
                 conditional_deps: List[Tuple[str, str]] = None,
                 provides: List[str] = None, requires_provider: List[str] = None,
                 after_provider: List[str] = None,
                 conflicts: List[str] = None, layer_type: str = "static",
                 generator: str = "", config_file: str = "",
                 sets: Dict[str, str] = None,
                 status: str = "active", status_desc: str = ""):
        self.name = name
        self.description = description
        self.version = version
        self.uuid = _layer_uuid(name, version)
        self.workdir = _layer_workdir(name, version)
        self.workdir_suffix = _layer_workdir_suffix(name, version)
        self.category = category
        self.deps = deps or []
        self.conditional_deps: List[Tuple[str, str]] = conditional_deps or []  # [(layer_name, condition)]
        self.provides = provides or []
        self.requires_provider = requires_provider or []
        self.after_provider = after_provider or []
        self.conflicts = conflicts or []
        self.layer_type = layer_type
        self.generator = generator
        self.config_file = config_file
        self.sets = sets or {}
        self.status = status
        self.status_desc = status_desc

    @classmethod
    def from_metadata_fields(cls, metadata_dict: Dict[str, str],
                           filepath: str = "", doc_mode: bool = False) -> Optional['EnvLayer']:
        """Create an EnvLayer from metadata fields."""
        # Check if this has layer information
        layer_name = metadata_dict.get(XEnv.layer_name(), "")
        if not layer_name:
            return None

        # Validate all X-Env-Layer fields against supported schema
        cls._validate_layer_fields(metadata_dict, filepath)

        description = metadata_dict.get(XEnv.layer_description(), "")
        version = metadata_dict.get(XEnv.layer_version(), "1.0.0")
        category = metadata_dict.get(XEnv.layer_category(), "general")
        layer_type = metadata_dict.get(XEnv.layer_type(), "static").strip().lower() or "static"
        generator = metadata_dict.get(XEnv.layer_generator(), "").strip()
        if layer_type not in ("static", "dynamic"):
            raise ValueError(f"Invalid layer type '{layer_type}' in {filepath}")
        if layer_type == "dynamic" and not generator:
            raise ValueError(f"Layer '{layer_name}' marked dynamic but no X-Env-Layer-Generator specified")
        status = metadata_dict.get(XEnv.layer_status(), "active")
        status_desc = ' '.join(metadata_dict.get(XEnv.layer_status_desc(), "").split())
        if status not in ("active", "experimental", "deprecated"):
            raise ValueError(f"Invalid layer status '{status}' in {filepath}")

        # Parse dependency lists
        requires_str = metadata_dict.get(XEnv.layer_requires(), "")
        requires, conditional_deps = cls._parse_requires(requires_str, doc_mode)

        provides_str = metadata_dict.get(XEnv.layer_provides(), "")
        provides = cls._parse_dependency_list(provides_str, doc_mode)

        requires_provider_str = metadata_dict.get(XEnv.layer_requires_provider(), "")
        requires_provider = cls._parse_dependency_list(requires_provider_str, doc_mode)

        after_provider_str = metadata_dict.get(XEnv.layer_after_provider(), "")
        after_provider = cls._parse_dependency_list(after_provider_str, doc_mode)
        if not doc_mode:
            for token in after_provider:
                if ':' in token:
                    raise ValueError(
                        f"{XEnv.layer_after_provider()}: '{token}' is a trait token - trait tokens "
                        f"cannot be used in AfterProvider (use RequiresProvider instead)"
                    )

        conflicts_str = metadata_dict.get(XEnv.layer_conflicts(), "")
        conflicts = cls._parse_dependency_list(conflicts_str, doc_mode)

        sets_str = metadata_dict.get(XEnv.layer_sets(), "")
        sets = cls._parse_sets(sets_str)

        # Infer config file from filepath if not provided
        import os
        config_file = os.path.basename(filepath) if filepath else f"{layer_name}.yaml"

        return cls(
            name=layer_name,
            description=description,
            version=version,
            category=category,
            deps=requires,
            conditional_deps=conditional_deps,
            provides=provides,
            requires_provider=requires_provider,
            after_provider=after_provider,
            conflicts=conflicts,
            layer_type=layer_type,
            generator=generator,
            config_file=config_file,
            sets=sets,
            status=status,
            status_desc=status_desc,
        )

    @staticmethod
    def _parse_requires(requires_str: str, doc_mode: bool = False) -> Tuple[List[str], List[Tuple[str, str]]]:
        """Parse X-Env-Layer-Requires into unconditional and conditional dep lists.

        A token of the form 'name when=expr' is conditional: returned as
        (name, expr) in the second list, only pulled into the build if expr
        evaluates to true against the provider index. All other tokens are
        unconditional and returned in the first list, validated the same way
        as every other dependency-list field.
        """
        if not requires_str.strip():
            return [], []

        import conditions as _cond

        unconditional_tokens = []
        conditional: List[Tuple[str, str]] = []

        for dep in requires_str.split(','):
            token = dep.strip()
            if not token:
                continue

            if ' when=' in token:
                layer_part, condition = token.split(' when=', 1)
                layer_name = layer_part.strip()
                condition = condition.strip()

                if re.search(r"\s", layer_name):
                    raise ValueError(
                        f"Invalid layer name '{layer_name}' in conditional requires"
                    )
                if not (doc_mode and '${' in layer_name):
                    if not re.match(r'^[A-Za-z0-9_:\-]+$', layer_name):
                        raise ValueError(
                            f"Invalid layer name '{layer_name}' in conditional requires"
                            f" - only alphanum, dash, underscore, colon allowed"
                        )
                _cond.validate(condition)
                conditional.append((layer_name, condition))
            else:
                unconditional_tokens.append(token)

        unconditional = EnvLayer._parse_dependency_list(','.join(unconditional_tokens), doc_mode) if unconditional_tokens else []
        return unconditional, conditional

    @staticmethod
    def _parse_dependency_list(depends_str: str, doc_mode: bool = False) -> List[str]:
        """Parse dependency string into list of layer names/IDs with environment variable evaluation."""
        if not depends_str.strip():
            return []

        import re
        deps = []
        for dep in depends_str.split(','):
            dep_name = dep.strip()
            if dep_name:
                # Find and evaluate environment variables in dependency names
                if '${' in dep_name:
                    dep_name = EnvLayer._evaluate_env_variables(dep_name, doc_mode)

                # Validate dependency name format
                if re.search(r"\s", dep_name):
                    raise ValueError(
                        f"Invalid dependency token '{dep_name}' - dependencies must be comma-separated without spaces/newlines inside a token")
                # In doc_mode, allow environment variable placeholders like ${VAR}-suffix
                if doc_mode and not re.match(r'^[A-Za-z0-9_:${}\-]+$', dep_name):
                    raise ValueError(f"Invalid dependency name '{dep_name}' - only alphanum, dash, underscore, colon, and environment variable placeholders allowed")
                elif not doc_mode and not re.match(r'^[A-Za-z0-9_:\-]+$', dep_name):
                    raise ValueError(f"Invalid dependency name '{dep_name}' - only alphanum, dash, underscore, colon allowed")
                deps.append(dep_name)
        return deps

    @staticmethod
    def _parse_sets(sets_str: str) -> Dict[str, str]:
        """Parse 'KEY=VALUE KEY2=VALUE2 ...' into a dict."""
        result: Dict[str, str] = {}
        for token in sets_str.split():
            if '=' not in token:
                raise ValueError(
                    f"Invalid Sets token '{token}' — expected KEY=VALUE"
                )
            key, value = token.split('=', 1)
            if not key:
                raise ValueError(f"Empty key in Sets token '{token}'")
            if key.startswith("IGconf_"):
                raise ValueError(
                    f"Sets key '{key}' uses IGconf_ prefix — use X-Env-Var instead"
                )
            result[key] = value
        return result

    @staticmethod
    def _evaluate_env_variables(text: str, doc_mode: bool = False) -> str:
        """Expand ${VAR} placeholders using environment variables.
        Raises on missing variables unless doc_mode=True (in which case placeholders are kept).
        - Iteratively expands (with cap) to support nested placeholders.
        """
        import os
        # Vatiables much conform to this regex
        pattern = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}')

        previous = text
        max_iterations = 10

        for _ in range(max_iterations):
            current = pattern.sub(lambda m: os.environ.get(m.group(1), m.group(0)), previous)
            if current == previous:
                break
            previous = current

        # If any ${...} remain:
        if pattern.search(previous):
            if doc_mode:
                return previous
            remaining = sorted({m.group(1) for m in pattern.finditer(previous)})
            raise ValueError(f"Unresolved environment variables: {', '.join(remaining)}")

        return previous

    @classmethod
    def _validate_layer_fields(cls, metadata_dict: Dict[str, str], filepath: str = "") -> None:
        """Validate that all X-Env-Layer fields are supported according to the schema"""
        # Import here to avoid circular imports
        try:
            from metadata_parser import SUPPORTED_FIELD_PATTERNS
        except ImportError:
            # If we can't import the schema, skip validation
            return

        # Get all X-Env-Layer fields from metadata
        layer_fields = {key: value for key, value in metadata_dict.items()
                       if key.startswith(XEnv.LAYER_PREFIX)}

        # Check each field against supported patterns
        for field_name in layer_fields.keys():
            if field_name not in SUPPORTED_FIELD_PATTERNS:
                # Check if it matches any pattern-based fields (shouldn't for layers, but be thorough)
                supported = False
                for pattern_key in SUPPORTED_FIELD_PATTERNS.keys():
                    if '*' in pattern_key and field_name.startswith(pattern_key.split('*')[0]):
                        supported = True
                        break

                if not supported:
                    filename = filepath.split('/')[-1] if filepath else "unknown"
                    raise ValueError(f"Unsupported layer field '{field_name}' in {filename}")

    def get_all_dependencies(self) -> List[str]:
        """Get all dependencies (only actual requires, not provider requirements)."""
        return self.deps

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary format for API compatibility."""
        return {
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "uuid": self.uuid,
            "workdir": self.workdir,
            "workdir_suffix": self.workdir_suffix,
            "category": self.category,
            "type": self.layer_type,
            "generator": self.generator,
            "depends": self.deps,
            "conditional_deps": self.conditional_deps,
            "optional_depends": [],  # Not currently supported
            "conflicts": self.conflicts,
            "config_file": self.config_file,
            "provides": self.provides,
            "provider_requires": self.requires_provider,
            "after_provider": self.after_provider,
            "sets": self.sets,
            "status": self.status,
            "status_desc": self.status_desc,
        }

    def __repr__(self) -> str:
        return f"EnvLayer(name='{self.name}', deps={self.deps}, provides={self.provides})"


class MetadataContainer:
    """Container for parsed metadata with variables and layer information."""

    def __init__(self, filepath: str = ""):
        self.filepath = filepath
        self.variables: Dict[str, EnvVariable] = {}
        self.traits: Dict[str, EnvTrait] = {}
        self.layer: Optional[EnvLayer] = None
        self.var_prefix: str = ""
        self.required_vars: List[str] = []
        self.optional_vars: List[str] = []
        self.raw_metadata: Dict[str, str] = {}

    @classmethod
    def from_metadata_dict(cls, metadata_dict: Dict[str, str],
                          filepath: str = "", doc_mode: bool = False) -> 'MetadataContainer':
        """Create a MetadataContainer from a metadata dictionary."""
        container = cls(filepath)
        container.raw_metadata = metadata_dict.copy()

        # Apply placeholder substitution to the metadata
        container.apply_placeholders()

        # Extract prefix
        container.var_prefix = container.raw_metadata.get(XEnv.var_prefix(), "").lower()

        # Extract layer information
        container.layer = EnvLayer.from_metadata_fields(container.raw_metadata, filepath, doc_mode)

        # Extract variables
        for key in container.raw_metadata.keys():
            if XEnv.is_base_var_field(key):
                # This is a base variable definition
                var_name = XEnv.extract_base_var_name(key)
                try:
                    # Note: source_layer and position will be set later by LayerManager
                    env_var = EnvVariable.from_metadata_fields(
                        var_name, container.raw_metadata, container.var_prefix,
                        source_layer="", position=0
                    )
                    container.variables[env_var.name] = env_var
                except ValueError as e:
                    # Re-raise to fail layer loading
                    raise ValueError(f"Invalid specifier for variable {var_name}: {e}")
                except Exception as e:
                    # Skip other types of errors - they'll be caught during validation
                    pass

        # Extract traits.
        trait_position = 0
        for key in container.raw_metadata.keys():
            if XEnv.is_trait_desc_field(key):
                local_name = XEnv.extract_trait_local_name(key)
                try:
                    trait = EnvTrait.from_metadata_fields(
                        local_name, container.raw_metadata, source=filepath, position=trait_position
                    )
                    container.traits[local_name] = trait
                    trait_position += 1
                except ValueError as e:
                    raise ValueError(f"Invalid specifier for trait {local_name}: {e}")

        # Eager unsupported-field check, mirroring EnvLayer. Runs after
        # trait discovery above (not before) since telling a base field
        # apart from a typo'd suffix needs the discovered local names.
        try:
            from metadata_parser import is_field_supported
        except ImportError:
            is_field_supported = None
        if is_field_supported is not None:
            for key in container.raw_metadata.keys():
                if (XEnv.is_trait_field(key) and not is_field_supported(key)
                        and not XEnv.is_base_trait_field(key, container.traits.keys())):
                    fname = filepath.split('/')[-1] if filepath else "unknown"
                    raise ValueError(f"Unsupported trait field '{key}' in {fname}")

        # Extract required/optional environment variable lists
        required_vars_str = container.raw_metadata.get(XEnv.var_requires(), "")
        if required_vars_str.strip():
            container.required_vars = [v.strip() for v in required_vars_str.split(',') if v.strip()]

        optional_vars_str = container.raw_metadata.get(XEnv.var_optional(), "")
        if optional_vars_str.strip():
            container.optional_vars = [v.strip() for v in optional_vars_str.split(',') if v.strip()]

        return container

    def get_settable_variables(self) -> Dict[str, EnvVariable]:
        """Get variables that should be set according to their Set directive."""
        return {name: var for name, var in self.variables.items()
                if var.should_set_in_environment()}

    def has_layer_info(self) -> bool:
        """Check if this container has layer information."""
        return self.layer is not None

    def _build_placeholders(self) -> Dict[str, str]:
        """Return dict with placeholder values for this file."""
        import os
        abs_path = os.path.abspath(self.filepath)
        # self.layer isn't built yet at this point, so read raw_metadata directly.
        layer_name = self.raw_metadata.get(XEnv.layer_name(), "")
        layer_version = self.raw_metadata.get(XEnv.layer_version(), "1.0.0")
        directory = os.path.dirname(abs_path)
        stem = os.path.splitext(os.path.basename(abs_path))[0]
        return {
            "FILENAME": os.path.basename(abs_path),
            "DIRECTORY": directory,
            "FILEPATH": abs_path,
            "STEM": stem,
            "DOTD": os.path.join(directory, stem + ".d"),
            "NAME": layer_name,
            "VERSION": layer_version,
            "UUID": _layer_uuid(layer_name, layer_version),
            "WORKDIR": _layer_workdir(layer_name, layer_version),
        }

    def _substitute_placeholders(self, text: str, placeholders: Dict[str, str]) -> str:
        """Replace ${NAME} in text with corresponding placeholder."""
        if "${" not in text:
            return text

        # Handle escaped \${...}
        ESCAPE_TOKEN = "<<LITERAL_DOLLAR_BRACE>>"
        text_escaped = text.replace("\\${", ESCAPE_TOKEN)

        def _repl(match):
            key = match.group(1)
            return placeholders.get(key, match.group(0))

        substituted = re.sub(r"\$\{([A-Z][A-Z0-9_]*)\}", _repl, text_escaped)
        return substituted.replace(ESCAPE_TOKEN, "${")

    def apply_placeholders(self):
        """Walk metadata and substitute placeholders in all string fields."""
        placeholders = self._build_placeholders()

        if not self.raw_metadata:
            return

        for key in list(self.raw_metadata.keys()):
            val = self.raw_metadata[key]
            if isinstance(val, str):
                self.raw_metadata[key] = self._substitute_placeholders(val, placeholders)

    def __repr__(self) -> str:
        return f"MetadataContainer(vars={len(self.variables)}, layer={self.layer is not None})"


class VariableResolver:
    """Resolves final variable values from multiple definitions using policy rules."""

    MAX_TRIGGER_ITERATIONS = 16

    def __init__(self):
        pass

    def resolve(self, variable_definitions: Dict[str, List[EnvVariable]],
                provider_index: Optional[Dict[str, Any]] = None,
                layers: Optional[Set[str]] = None) -> Dict[str, EnvVariable]:
        """
        Resolve variables and trigger injections until the injected set reaches
        a stable fixed point. 'provider_index' and 'layers' are passed through
        to condition evaluation so has() and layer() work inside variable
        Triggers:/Conflicts:.
        """
        max_iterations = self.MAX_TRIGGER_ITERATIONS
        base_defs: Dict[str, List[EnvVariable]] = {k: list(v) for k, v in variable_definitions.items()}
        current_defs: Dict[str, List[EnvVariable]] = self._normalise_definition_map(base_defs)
        current_signature = self._definition_map_signature(current_defs)

        for _ in range(max_iterations):
            resolved = self._resolve_pass(current_defs)
            trigger_defs = self._collect_trigger_definitions(resolved, provider_index, layers)
            next_defs = self._merge_base_and_triggers(base_defs, trigger_defs)
            next_signature = self._definition_map_signature(next_defs)
            if next_signature == current_signature:
                return resolved
            current_defs = next_defs
            current_signature = next_signature

        raise ValueError(
            "Trigger resolution did not converge after "
            f"{max_iterations} iterations (possible cyclic trigger dependencies)"
        )

    @staticmethod
    def _definition_key(env_var: EnvVariable) -> Tuple[Any, ...]:
        """Return a stable key representing one variable definition."""
        return (
            env_var.name,
            env_var.value,
            env_var.set_policy,
            env_var.source_layer,
            env_var.position,
            env_var.required,
            getattr(env_var, "validation_rule", ""),
            env_var.anchor_name,
        )

    def _normalise_definition_map(
        self,
        definition_map: Dict[str, List[EnvVariable]],
    ) -> Dict[str, List[EnvVariable]]:
        """
        Return a map with exact duplicate definitions removed while preserving
        relative ordering.
        """
        normalised: Dict[str, List[EnvVariable]] = {}
        for name, defs in definition_map.items():
            seen = set()
            deduped: List[EnvVariable] = []
            for env_var in defs:
                key = self._definition_key(env_var)
                if key in seen:
                    continue
                seen.add(key)
                deduped.append(env_var)
            normalised[name] = deduped
        return normalised

    def _merge_base_and_triggers(
        self,
        base_defs: Dict[str, List[EnvVariable]],
        trigger_defs: Dict[str, List[EnvVariable]],
    ) -> Dict[str, List[EnvVariable]]:
        """
        Compose the next definition map from immutable base definitions plus
        trigger-injected definitions generated for the current iteration.
        """
        merged: Dict[str, List[EnvVariable]] = {k: list(v) for k, v in base_defs.items()}
        for name, defs in trigger_defs.items():
            merged.setdefault(name, []).extend(defs)
        return self._normalise_definition_map(merged)

    def _definition_map_signature(self, definition_map: Dict[str, List[EnvVariable]]) -> Tuple[Any, ...]:
        """Build a stable signature so we can detect fixed-point convergence."""
        signature = []
        for name in sorted(definition_map.keys()):
            defs = definition_map[name]
            signature.append((name, tuple(self._definition_key(env_var) for env_var in defs)))
        return tuple(signature)

    def _resolve_pass(self, variable_definitions: Dict[str, List[EnvVariable]]) -> Dict[str, EnvVariable]:
        """
        Resolve final variable values using policy rules:
        a) If any variable is defined as force, use the last force definition.
        b) Else if any immediate, use the first one provided the variable is not set in the env.
        c) If lazy, use the last one provided the variable is not set in the env.

        Args:
            variable_definitions: Dict mapping variable names to lists of EnvVariable definitions

        Returns:
            Dict mapping variable names to the resolved EnvVariable instance in layer dependency order
        """
        import os
        resolved = {}

        # Get all variables and sort by their earliest position to maintain layer dependency order
        all_vars = []
        for var_name, definitions in variable_definitions.items():
            if definitions:
                earliest_position = min(d.position for d in definitions)
                all_vars.append((var_name, definitions, earliest_position))

        # Sort by earliest position to maintain layer dependency order
        all_vars.sort(key=lambda x: x[2])

        for var_name, definitions, _ in all_vars:
            resolved_var = self._resolve_single_variable(var_name, definitions)
            if resolved_var:
                # Merge triggers from all definitions so upstream triggers are preserved
                merged_triggers = self._merge_unique_triggers(definitions)
                if merged_triggers:
                    resolved_var.triggers = merged_triggers
                resolved[var_name] = resolved_var
            elif var_name in os.environ:
                # Variable is in environment - keep triggers so they can still fire
                first_def = definitions[0]
                merged_triggers = self._merge_unique_triggers(definitions)
                # Merge conflicts from definitions so env/CLI overrides carry conflict metadata
                merged_conflicts = self._merge_unique_conflicts(definitions)
                max_position = max(d.position for d in definitions)
                env_var = EnvVariable(
                    name=var_name,
                    value=os.environ[var_name],
                    description=first_def.description,
                    required=first_def.required,
                    validator=first_def.validator,
                    validation_rule=getattr(first_def, "validation_rule", ""),
                    set_policy="already_set",
                    source_layer=first_def.source_layer,
                    position=max_position,
                    anchor_name=first_def.anchor_name,
                    triggers=merged_triggers,
                    conflicts=merged_conflicts,
                )
                resolved[var_name] = env_var

        return resolved

    @staticmethod
    def _merge_unique_triggers(definitions: List[EnvVariable]) -> List[TriggerRule]:
        """Collect trigger rules from definitions preserving first-seen order."""
        seen = set()
        merged: List[TriggerRule] = []
        for definition in definitions:
            for trig in getattr(definition, "triggers", []) or []:
                key = (
                    trig.condition,
                    trig.action,
                    trig.target,
                    trig.value,
                    trig.policy,
                )
                if key in seen:
                    continue
                seen.add(key)
                merged.append(trig)
        return merged

    @staticmethod
    def _merge_unique_conflicts(definitions: List[EnvVariable]) -> List[str]:
        """Collect conflict specs from definitions preserving first-seen order."""
        seen = set()
        merged: List[str] = []
        for definition in definitions:
            for conflict in getattr(definition, "conflicts", []) or []:
                if conflict in seen:
                    continue
                seen.add(conflict)
                merged.append(conflict)
        return merged

    def _collect_trigger_definitions(self, resolved: Dict[str, EnvVariable],
                                      provider_index: Optional[Dict[str, Any]] = None,
                                      layers: Optional[Set[str]] = None) -> Dict[str, List[EnvVariable]]:
        """Build trigger-sourced definitions based on resolved values."""
        trigger_defs: Dict[str, List[EnvVariable]] = {}
        for env_var in resolved.values():
            for rule in getattr(env_var, "triggers", []) or []:
                if rule.condition is not None and not self._trigger_condition_matches(
                    rule.condition,
                    resolved,
                    env_var.source_layer,
                    provider_index,
                    layers,
                ):
                    continue
                if rule.action != "set":
                    raise ValueError(f"Unsupported trigger action '{rule.action}' for variable '{env_var.name}'")

                # If the target variable already exists, inherit its validation metadata
                target_template: Optional[EnvVariable] = resolved.get(rule.target)
                target_validator = getattr(target_template, "validator", None) if target_template else None
                target_validation_rule = getattr(target_template, "validation_rule", "") if target_template else ""
                target_required = getattr(target_template, "required", False) if target_template else False
                target_anchor = getattr(target_template, "anchor_name", None) if target_template else None
                target_description = getattr(target_template, "description", "") if target_template else ""
                description = target_description or f"Triggered by {env_var.name}"

                injected = EnvVariable(
                    name=rule.target,
                    value=rule.value,
                    description=description,
                    required=target_required,
                    validator=target_validator,
                    validation_rule=target_validation_rule,
                    set_policy=rule.policy or TRIGGER_DEFAULT_POLICY,
                    source_layer=env_var.source_layer or "trigger",
                    position=env_var.position,
                    anchor_name=target_anchor,
                    triggers=[],
                )
                trigger_defs.setdefault(rule.target, []).append(injected)
        return trigger_defs

    def _trigger_condition_matches(
        self,
        condition: str,
        resolved: Dict[str, EnvVariable],
        source_layer: Optional[str] = None,
        provider_index: Optional[Dict[str, Any]] = None,
        layers: Optional[Set[str]] = None,
    ) -> bool:
        """
        Evaluate a trigger condition expression against resolved variables.

        Delegates to conditions.evaluate(). Builds the variable lookup dict
        from resolved variables with os.environ overrides applied, so that
        env-level overrides (e.g. IGconf_device_class=pi5 on the command line)
        are honoured when evaluating trigger conditions.

        See conditions.py for expression syntax.
        """
        import os
        import conditions as _cond

        variables = {
            name: str(os.environ.get(name, var.value) or "")
            for name, var in resolved.items()
        }
        for k, v in os.environ.items():
            if k not in variables:
                variables[k] = v

        layer_note = f" (layer: {source_layer})" if source_layer else ""
        try:
            return _cond.evaluate(condition, variables, provider_index, layers)
        except ValueError as e:
            raise ValueError(f"{e}{layer_note}") from e

    def _resolve_single_variable(self, var_name: str, definitions: List[EnvVariable]) -> Optional[EnvVariable]:
        """Resolve a single variable using policy rules."""
        import os

        # Separate definitions by policy
        force_defs = [d for d in definitions if d.set_policy == "force"]
        immediate_defs = [d for d in definitions if d.set_policy == "immediate"]
        lazy_defs = [d for d in definitions if d.set_policy == "lazy"]
        skip_defs = [d for d in definitions if d.set_policy == "skip"]

        # Rule a: If any variable is defined as force, use the last force definition
        if force_defs:
            return self._get_last_by_position(force_defs)

        # Rule b: Else if any immediate, use the first one provided the variable is not set in the env
        elif immediate_defs and var_name not in os.environ:
            return self._get_first_by_position(immediate_defs)

        # Rule c: If lazy, use the last one provided the variable is not set in the env
        elif lazy_defs and var_name not in os.environ:
            return self._get_last_by_position(lazy_defs)

        # Rule d: If only skip, still return one so validation can check required
        elif skip_defs:
            return self._get_last_by_position(skip_defs)

        # Variable is set in environment or no applicable definitions
        return None

    @staticmethod
    def _get_first_by_position(definitions: List[Any]) -> Any:
        """
        Get the earliest definition by position.
        If positions tie, prefer the first definition in list order.
        Generic over any object with a '.position' attribute - also used by
        TraitRegistry for X-Env-Trait-* Set-policy resolution.
        """
        best_idx = 0
        best = definitions[0]
        for idx, definition in enumerate(definitions[1:], start=1):
            if definition.position < best.position:
                best_idx = idx
                best = definition
            elif definition.position == best.position and idx < best_idx:
                best_idx = idx
                best = definition
        return best

    @staticmethod
    def _get_last_by_position(definitions: List[Any]) -> Any:
        """
        Get the latest definition by position.
        If positions tie, prefer the last definition in list order.
        Generic over any object with a '.position' attribute - also used by
        TraitRegistry for X-Env-Trait-* Set-policy resolution.
        """
        best_idx = 0
        best = definitions[0]
        for idx, definition in enumerate(definitions[1:], start=1):
            if definition.position > best.position:
                best_idx = idx
                best = definition
            elif definition.position == best.position and idx > best_idx:
                best_idx = idx
                best = definition
        return best

