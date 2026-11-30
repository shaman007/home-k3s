#!/usr/bin/env python3
"""Generate narrowly matched CEL exceptions from a reviewed, explicit catalog."""

import argparse
import hashlib
import json
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "kyverno/exception-catalog.json"
OUTPUT = ROOT / "kyverno/policy-exceptions-verified.yaml"
POLICIES = {
    "require-run-as-nonroot": "root",
    "disallow-privilege-escalation": "escalation",
    "disallow-privileged-containers": "privileged",
    "require-drop-all-capabilities": "capabilities",
    "restrict-seccomp-strict": "seccomp",
}


# Reviewed application roles only; permission-init exceptions retain their smaller
# allowlist. The separately validated FRR routing declaration below is the only
# non-privileged SYS_ADMIN exception; application contracts cannot grant it.
APPLICATION_CAPABILITIES = {
    ("metallb-system", "metallb-frr-k8s", "controller"): ({"NET_RAW"}, 0, False),
    ("metallb-system", "metallb-frr-k8s", "reloader"): ({"DAC_OVERRIDE"}, 0, False),
    ("mail", "rspamd-spam-trainer", "trainer"): (
        {"CHOWN", "DAC_OVERRIDE", "KILL", "SETGID", "SETUID", "SYS_CHROOT"},
        0,
        False,
    ),
    ("backup-rsync", "backup-rsync", "sshd"): (
        {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID", "SYS_CHROOT", "NET_BIND_SERVICE"},
        0,
        False,
    ),
    ("mail", "postfix", "postfix-mail"): (
        {
            "CHOWN",
            "DAC_OVERRIDE",
            "FOWNER",
            "FSETID",
            "KILL",
            "SETGID",
            "SETUID",
            "NET_BIND_SERVICE",
        },
        0,
        False,
    ),
    ("mail", "postfix", "confirmation-expiry"): (
        {"DAC_OVERRIDE", "SETUID", "SETGID"},
        0,
        False,
    ),
    ("mail", "dovecot", "dovecot-mail"): (
        {
            "CHOWN",
            "DAC_OVERRIDE",
            "FOWNER",
            "FSETID",
            "KILL",
            "SETGID",
            "SETUID",
            "NET_BIND_SERVICE",
            "SYS_CHROOT",
        },
        0,
        False,
    ),
    ("plex", "plex", "plex"): (
        {"CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "SETGID", "SETUID"},
        0,
        False,
    ),
    ("nextcloud", "collabora-collabora-online", "collabora-online"): (
        {"CHOWN", "FOWNER", "SYS_CHROOT"},
        1001,
        True,
    ),
    ("ripe-atlas", "ripe-atlas", "ripe-atlas"): (
        {
            "CHOWN",
            "DAC_OVERRIDE",
            "FOWNER",
            "FSETID",
            "KILL",
            "SETUID",
            "SETGID",
            "SETPCAP",
            "NET_RAW",
        },
        0,
        True,
    ),
}


SPEAKER_GUARDS = {
    "privileged": False,
    "allowPrivilegeEscalation": False,
    "readOnlyRootFilesystem": True,
    "runAsNonRoot": False,
    "runAsUser": 0,
    "runAsGroup": 0,
    "seccompProfile": {"type": "RuntimeDefault"},
    "capabilities": {"drop": ["ALL"], "add": ["NET_RAW"]},
}


def is_speaker(entry):
    """Recognize only the reviewed MetalLB speaker DaemonSet identity."""
    return (entry["kind"], entry["namespace"], entry["name"]) == (
        "DaemonSet",
        "metallb-system",
        "metallb-speaker",
    )


def literal(value):
    """Encode a deterministic JSON literal for inclusion in a CEL expression."""
    return json.dumps(value, sort_keys=True)


def owner(kind, name, uid=None):
    """Build a CEL controller-owner constraint with an optional exact owner UID."""
    terms = [
        f"o.kind == {literal(kind)}",
        f"o.name == {name}",
        "o.?controller.orValue(false) == true",
    ]
    if uid:
        terms.append(f"o.uid == {literal(uid)}")
    return "object.metadata.?ownerReferences.orValue([]).exists(o, " + " && ".join(terms) + ")"


def identity(entry):
    """Match the reviewed workload and its permitted controller-owned descendants."""
    kind, name = entry["kind"], entry["name"]
    direct = f"(object.kind == {literal(kind)} && object.metadata.name == {literal(name)})"
    if kind == "Pod":
        ref = entry["owner"]
        return direct + " && " + owner(ref["kind"], literal(ref["name"]), ref["uid"])
    if kind == "Deployment":
        label = "object.metadata.?labels.orValue({})"
        has_hash = (
            f'"pod-template-hash" in '
            f"{label}"
            f" && "
            f"{label}"
            f'["pod-template-hash"].matches("^[a-z0-9]'
            f'{{1,10}}$")'
        )
        rs_name = f'{literal(name + "-")} + {label}["pod-template-hash"]'
        rs = (
            f'(object.kind == "ReplicaSet" && '
            f"{has_hash}"
            f" && object.metadata.name == "
            f"{rs_name}"
            f" && "
            f"{owner('Deployment', literal(name))}"
            f")"
        )
        pod = (
            f'(object.kind == "Pod" && '
            f"{has_hash}"
            f" && "
            f"{owner('ReplicaSet', rs_name)}"
            f" && object.metadata.name.startsWith("
            f"{rs_name}"
            f' + "-"))'
        )
        return f"({direct} || {rs} || {pod})"
    if kind in ("StatefulSet", "DaemonSet"):
        pattern = "^" + re.escape(name) + ("-[0-9]+$" if kind == "StatefulSet" else "-[a-z0-9]+$")
        pod = (
            f'(object.kind == "Pod" && '
            f"object.metadata.name.matches("
            f"{literal(pattern)}"
            f") && "
            f"{owner(kind, literal(name))}"
            f")"
        )
        return f"({direct} || {pod})"
    if kind == "CronJob":
        pattern = "^" + re.escape(name) + "-[0-9]{8,12}$"
        job = (
            f'(object.kind == "Job" && '
            f"object.metadata.name.matches("
            f"{literal(pattern)}"
            f") && "
            f"{owner('CronJob', literal(name))}"
            f")"
        )
        pod = (
            f'(object.kind == "Pod" && '
            f"object.metadata.?ownerReferences.orValue"
            f'([]).exists(o, o.kind == "Job" && '
            f"o.?controller.orValue(false) == true && "
            f"o.name.matches("
            f"{literal(pattern)}"
            f") && object.metadata.name.startsWith(o.n"
            f'ame + "-")))'
        )
        return f"({direct} || {job} || {pod})"
    raise ValueError(f"Unsupported workload kind: {kind}")


def compliant(policy):
    """Build the CEL condition for a container satisfying the selected security policy."""
    if policy == "require-run-as-nonroot":
        return (
            "c.?securityContext.?runAsNonRoot.orValue"
            "(p.spec.?securityContext.?runAsNonRoot.o"
            "rValue(false)) == true"
        )
    if policy == "disallow-privilege-escalation":
        return "c.?securityContext.?allowPrivilegeEscalation.orValue(true) == false"
    if policy == "disallow-privileged-containers":
        return "c.?securityContext.?privileged.orValue(false) == false"
    if policy == "require-drop-all-capabilities":
        return (
            '"ALL" in c.?securityContext.?capabilities.?drop.orValue([]) && '
            'c.?securityContext.?capabilities.?add.orValue([]).all(cap, cap == "NET_BIND_SERVICE")'
        )
    if policy == "restrict-seccomp-strict":
        return (
            "c.?securityContext.?seccompProfile.?type"
            ".orValue(p.spec.?securityContext.?seccom"
            'pProfile.?type.orValue("")) in '
            '["RuntimeDefault", "Localhost"]'
        )
    raise ValueError(policy)


def image_repository(image):
    """Remove a tag/digest while preserving an explicit registry and port."""
    if not (isinstance(image, str) and image and (not any((c.isspace() for c in image)))):
        raise AssertionError
    image = image.split("@", 1)[0]
    slash = image.rfind("/")
    if not slash > 0:
        raise AssertionError("Reviewed images require an explicit registry/repository")
    colon = image.rfind(":")
    return image[:colon] if colon > slash else image


def image_expression(image):
    """Match exactly the reviewed image repository with optional tags and digests."""
    repository = image_repository(image)
    pattern = (
        "^"
        + re.escape(repository)
        + r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@sha256:[a-fA-F0-9]{64})?$"
    )
    return f"c.image.matches({literal(pattern)})"


def add_capability_fields(fields, rule):
    """Validate exact capability declarations and append their guarded CEL terms."""
    if set(rule) not in (
        {"image", "capabilities"},
        {"image", "capabilities", "runAsUser", "allowPrivilegeEscalation"},
    ):
        raise AssertionError
    caps = rule["capabilities"]
    if not isinstance(caps, list):
        raise AssertionError
    if not (caps and len(caps) == len(set(caps))):
        raise AssertionError
    if "runAsUser" not in rule:
        if not set(caps) <= {"CHOWN", "DAC_OVERRIDE", "DAC_READ_SEARCH", "FOWNER"}:
            raise AssertionError
    actual = "c.?securityContext.?capabilities.?add.orValue([])"
    fields.extend(
        [
            "c.?securityContext.?privileged.orValue(false) == false",
            (
                (
                    f"has(c.securityContext) && "
                    f"has(c.securityContext.allowPrivilegeEsca"
                    f"lation) && "
                    f"c.securityContext.allowPrivilegeEscalati"
                    f"on == "
                    f"{literal(rule['allowPrivilegeEscalation'])}"
                )
                if "runAsUser" in rule
                else "c.?securityContext.?allowPrivilegeEscalation.orValue(true) == false"
            ),
            (
                f"c.?securityContext.?runAsUser.orValue(p."
                f"spec.?securityContext.?runAsUser.orValue"
                f"("
                f"{(0 if 'runAsUser' in rule else -1)}"
                f")) == "
                f"{rule.get('runAsUser', 0)}"
            ),
            'c.?securityContext.?capabilities.?drop.orValue([]) == ["ALL"]',
            f"{actual}.size() == {len(caps)}",
            f"{actual}.all(cap, cap in {literal(caps)})",
            f"{literal(caps)}.all(cap, cap in {actual})",
        ]
    )


def approved(policy, allowed):
    """Build guarded CEL alternatives for explicitly reviewed container exceptions."""
    clauses = []
    for name, rule in sorted(allowed.items()):
        if not (rule["image"] and "*" not in rule["image"]):
            raise AssertionError
        fields = [f"c.name == {literal(name)}", image_expression(rule["image"])]
        if policy == "require-run-as-nonroot":
            fields.append(
                (
                    "c.?securityContext.?runAsUser.orValue(p."
                    "spec.?securityContext.?runAsUser.orValue"
                    "(0)) == 0"
                )
            )
        if policy == "require-drop-all-capabilities" and rule.get("requireFrrRouting"):
            fields.extend(guard_terms("c", FRR_ROUTING_GUARDS))
        elif policy == "require-drop-all-capabilities" and not rule.get("requirePrivileged"):
            add_capability_fields(fields, rule)
        if policy in ("require-drop-all-capabilities", "restrict-seccomp-strict") and rule.get(
            "requirePrivileged"
        ):
            if not set(rule) == {
                "image",
                "requirePrivileged",
                "capabilityDeclaration",
                "seccompDeclaration",
            }:
                raise AssertionError
            if rule["requirePrivileged"] is not True:
                raise AssertionError
            fields.extend(
                [
                    (
                        f"c.?securityContext.?capabilities.orValue"
                        f"({{}}) == "
                        f"{literal(rule['capabilityDeclaration'])}"
                    ),
                    (
                        f"c.?securityContext.?seccompProfile.orVal"
                        f"ue({{}}) == "
                        f"{literal(rule['seccompDeclaration'])}"
                    ),
                ]
            )
        if rule.get("requireHardened"):
            if not policy == "require-run-as-nonroot":
                raise AssertionError
            if not set(rule) == {"image", "requireHardened"}:
                raise AssertionError
            fields.extend(
                [
                    "c.?securityContext.?runAsUser.orValue(-1) == 0",
                    "c.?securityContext.?runAsGroup.orValue(-1) == 0",
                    "c.?securityContext.?privileged.orValue(false) == false",
                    "c.?securityContext.?allowPrivilegeEscalation.orValue(true) == false",
                    'c.?securityContext.?capabilities.?drop.orValue([]) == ["ALL"]',
                    "c.?securityContext.?capabilities.?add.orValue([]).size() == 0",
                    'c.?securityContext.?seccompProfile.?type.orValue("") == "RuntimeDefault"',
                ]
            )
        if rule.get("requirePrivileged"):
            fields.append("c.?securityContext.?privileged.orValue(false) == true")
        clauses.append("(" + " && ".join(fields) + ")")
    return "(" + " || ".join(clauses) + ")" if clauses else "false"


def guard_terms(variable, expected):
    """Pin reviewed guards; capability set order is immaterial."""
    terms = []
    for field, value in sorted(expected.items()):
        if field not in {
            "privileged",
            "allowPrivilegeEscalation",
            "readOnlyRootFilesystem",
            "runAsNonRoot",
            "runAsUser",
            "runAsGroup",
            "seccompProfile",
            "capabilities",
        }:
            raise AssertionError
        actual = f"{variable}.?securityContext.?{field}"
        if field == "capabilities":
            if not set(value) <= {"add", "drop"}:
                raise AssertionError
            for operation in ["add", "drop"]:
                caps = value.get(operation, [])
                current = f"{actual}.?{operation}.orValue([])"
                terms += [
                    f"{current}.size() == {len(caps)}",
                    f"{current}.all(cap, cap in {literal(caps)})",
                    f"{literal(caps)}.all(cap, cap in {current})",
                ]
        else:
            default = "false" if field == "privileged" else "null"
            if variable == "c" and field in {
                "runAsNonRoot",
                "runAsUser",
                "runAsGroup",
                "seccompProfile",
            }:
                default = f"p.spec.?securityContext.?{field}.orValue(null)"
            terms.append(f"{actual}.orValue({default}) == {literal(value)}")
    return terms


def validate_speaker(entry):
    """Pin the reviewed speaker identity, roles, image repository and guards."""
    if not set(entry["policies"]) == {
        "require-run-as-nonroot",
        "require-drop-all-capabilities",
    }:
        raise AssertionError
    if not entry["serviceAccount"] == "metallb-speaker":
        raise AssertionError
    if not entry["requiredGuards"] == {"containers": {"speaker": SPEAKER_GUARDS}}:
        raise AssertionError
    for reviewed in entry["policies"].values():
        if not set(reviewed.get("containers", {})) == {"speaker"}:
            raise AssertionError
        if not (not reviewed.get("initContainers") and (not reviewed.get("ephemeralContainers"))):
            raise AssertionError
        if (
            not image_repository(reviewed["containers"]["speaker"]["image"])
            == "quay.io/metallb/speaker"
        ):
            raise AssertionError


def validate_privileged_rules(entry, policy, config):
    """Require matching privileged approval, snapshots and declaration contracts."""
    for section, rules in config.items():
        for name, rule in rules.items():
            if not rule.get("requirePrivileged"):
                if not policy != "restrict-seccomp-strict":
                    raise AssertionError
                continue
            if "disallow-privileged-containers" not in entry["policies"]:
                raise AssertionError
            reviewed = entry["policies"]["disallow-privileged-containers"].get(section, {})
            if not (name in reviewed and reviewed[name]["image"] == rule["image"]):
                raise AssertionError
            snapshot = next(c for c in entry["snapshot"][section] if c["name"] == name)
            sc = snapshot["securityContext"]
            if not (sc["privileged"] is True and snapshot["image"] == rule["image"]):
                raise AssertionError
            if not rule["capabilityDeclaration"] == sc.get("capabilities", {}):
                raise AssertionError
            if not rule["seccompDeclaration"] == sc.get("seccompProfile", {}):
                raise AssertionError


def validate_init_capability_rule(entry, name, rule):
    """Require permission-init capability approval to match the reviewed root role."""
    root_roles = entry["policies"]["require-run-as-nonroot"].get("initContainers", {})
    if not (name in root_roles and root_roles[name]["image"] == rule["image"]):
        raise AssertionError
    if not set(rule) == {"image", "capabilities"}:
        raise AssertionError


FRR_ROUTING_GUARDS = {
    "runAsUser": 0,
    "runAsGroup": 0,
    "runAsNonRoot": False,
    "privileged": False,
    "allowPrivilegeEscalation": False,
    "readOnlyRootFilesystem": True,
    "seccompProfile": {"type": "RuntimeDefault"},
    "capabilities": {"add": ["NET_ADMIN", "NET_RAW", "SYS_ADMIN", "NET_BIND_SERVICE"]},
}


def validate_frr_capability_rule(entry, name, rule, key):
    """Validate the reviewed FRR routing capability and image identity together."""
    if key != ("metallb-system", "metallb-frr-k8s", "frr"):
        raise AssertionError
    if entry["kind"] != "DaemonSet":
        raise AssertionError
    if set(rule) != {"image", "requireFrrRouting"}:
        raise AssertionError
    if rule["requireFrrRouting"] is not True:
        raise AssertionError
    if entry["requiredGuards"]["containers"][name] != FRR_ROUTING_GUARDS:
        raise AssertionError
    if not (
        entry["policies"]["require-run-as-nonroot"]["containers"][name]["image"] == rule["image"]
    ):
        raise AssertionError
    if image_repository(rule["image"]) != "quay.io/frrouting/frr":
        raise AssertionError


def validate_speaker_capability_rule(name, rule):
    """Retain only the exact speaker NET_RAW capability contract."""
    if not name == "speaker":
        raise AssertionError
    if not set(rule) == {
        "image",
        "capabilities",
        "runAsUser",
        "allowPrivilegeEscalation",
    }:
        raise AssertionError
    if not (rule["capabilities"] == ["NET_RAW"] and rule["runAsUser"] == 0):
        raise AssertionError
    if rule["allowPrivilegeEscalation"] is not False:
        raise AssertionError


def validate_main_capability_rule(entry, name, rule):
    """Require the exact reviewed speaker or application capability contract."""
    if is_speaker(entry):
        validate_speaker_capability_rule(name, rule)
        return
    key = (entry["namespace"], entry["name"], name)
    if rule.get("requireFrrRouting"):
        validate_frr_capability_rule(entry, name, rule, key)
        return
    expected_kind = "Deployment"
    if key[:2] == ("metallb-system", "metallb-frr-k8s"):
        expected_kind = "DaemonSet"
    elif key[:2] == ("mail", "rspamd-spam-trainer"):
        expected_kind = "CronJob"
    if not entry["kind"] == expected_kind:
        raise AssertionError
    if key not in APPLICATION_CAPABILITIES:
        raise AssertionError
    caps, uid, escalation = APPLICATION_CAPABILITIES[key]
    if not set(rule) == {"image", "capabilities", "runAsUser", "allowPrivilegeEscalation"}:
        raise AssertionError
    if not set(rule["capabilities"]) == caps:
        raise AssertionError
    if not (rule["runAsUser"] == uid and rule["allowPrivilegeEscalation"] is escalation):
        raise AssertionError
    review_policy = "disallow-privilege-escalation" if escalation else "require-run-as-nonroot"
    reviewed = entry["policies"][review_policy]["containers"]
    if not (name in reviewed and reviewed[name]["image"] == rule["image"]):
        raise AssertionError


def validate_capability_rules(entry, config):
    """Validate each permitted capability role without widening exception scope."""
    if config.get("ephemeralContainers"):
        raise AssertionError
    if not (config.get("initContainers") or config.get("containers")):
        raise AssertionError
    for name, rule in config.get("initContainers", {}).items():
        if rule.get("requirePrivileged"):
            continue
        validate_init_capability_rule(entry, name, rule)
    for name, rule in config.get("containers", {}).items():
        if rule.get("requirePrivileged"):
            continue
        validate_main_capability_rule(entry, name, rule)


def required_guard_terms(entry):
    """Constrain reviewed guards and compliant companions without granting new roles."""
    terms = []
    for section, roles in entry.get("requiredGuards", {}).items():
        if section not in ("containers", "initContainers"):
            raise AssertionError
        for name, guards in roles.items():
            companion = entry.get("reviewedCompanions", {}).get(section, {}).get(name)
            if not (
                any((name in config.get(section, {}) for config in entry["policies"].values()))
                or companion
            ):
                raise AssertionError
            if not guards:
                raise AssertionError
            conditions = guard_terms("c", guards)
            if companion:
                # This only constrains an already compliant companion; it never
                # grants an exception role or bypasses any policy's compliant().
                if not set(companion) == {"image"}:
                    raise AssertionError
                snapshot = next(c for c in entry["snapshot"][section] if c["name"] == name)
                if not snapshot["image"] == companion["image"]:
                    raise AssertionError
                conditions.append(image_expression(companion["image"]))
            terms.append(
                f"p.spec.?{section}.orValue([]).exists(c, c.name == {literal(name)} && "
                + " && ".join(conditions)
                + ")"
            )
    return terms


def expression(entry, policy):
    """Combine workload identity, compliance, and reviewed exception constraints in CEL."""
    config = entry["policies"][policy]
    if is_speaker(entry):
        validate_speaker(entry)
    if policy in ("require-drop-all-capabilities", "restrict-seccomp-strict"):
        validate_privileged_rules(entry, policy, config)
    if policy == "require-drop-all-capabilities":
        validate_capability_rules(entry, config)
    ok = compliant(policy)
    terms = []
    actual = []
    for section in ["containers", "initContainers", "ephemeralContainers"]:
        allow = approved(policy, config.get(section, {}))
        collection = f"p.spec.?{section}.orValue([])"
        terms.append(f"{collection}.all(c, ({ok}) || {allow})")
        if allow != "false":
            actual.append(f"{collection}.exists(c, !({ok}) && {allow})")
    if not actual:
        raise AssertionError
    terms.append("(" + " || ".join(actual) + ")")
    terms.extend(required_guard_terms(entry))
    terms.extend(guard_terms("p.spec", entry.get("requiredPodGuards", {})))
    account = entry["serviceAccount"]
    terms.insert(0, f'p.spec.?serviceAccountName.orValue("default") == {literal(account)}')
    for key, value in sorted(entry["labels"].items()):
        terms.insert(
            0,
            (
                f"has(p.metadata.labels) && "
                f"{literal(key)}"
                f" in p.metadata.labels && "
                f"p.metadata.labels["
                f"{literal(key)}"
                f"] == "
                f"{literal(value)}"
            ),
        )
    normalized = (
        '(object.kind == "Pod" ? object : '
        'object.kind == "CronJob" ? '
        "object.spec.jobTemplate.spec.template : "
        "object.spec.template)"
    )
    condition = (
        f"object.metadata.namespace == {literal(entry['namespace'])} &&\n"
        f"{identity(entry)} &&\n"
        f"[{normalized}].exists(p,\n  " + " &&\n  ".join(terms) + "\n)"
    )
    # These conditions already handle Pod/controller paths explicitly. Bind the
    # original object so Kyverno 1.20 cannot autogen-rewrite those paths twice.
    # Preserve JSON string literals when rebinding the CEL identifier.
    condition = re.sub(
        r'"(?:\\.|[^"\\])*"|\bobject\b',
        lambda token: "workload" if token.group() == "object" else token.group(),
        condition,
    )
    return "[object].exists(workload,\n" + condition + "\n)"


def exception_name(entry, policy):
    """Build the deterministic policy-exception name for a reviewed workload."""
    name = f"verified-{POLICIES[policy]}-{entry['namespace']}-{entry['name']}"
    if len(name) > 63:
        name = name[:54].rstrip("-") + "-" + hashlib.sha256(name.encode()).hexdigest()[:8]
    return name


def generate(catalog):
    """Validate the reviewed catalog and emit narrowly scoped CEL policy exceptions."""
    if not catalog["exceptionNamespace"] == "kyverno":
        raise AssertionError
    names = set()
    for entry in catalog["entries"]:
        if not entry["namespace"] not in ("kyverno", "kube-system", "crowdsec", "lenka"):
            raise AssertionError
        if not (entry["labels"] and entry["reason"] and entry["evidence"]):
            raise AssertionError
        for policy in sorted(entry["policies"]):
            if policy not in POLICIES:
                raise AssertionError
            cap_properties = {}
            if policy == "require-drop-all-capabilities":
                for section, key in [
                    ("initContainers", "approved-init-capabilities"),
                    ("containers", "approved-main-capabilities"),
                ]:
                    rules = entry["policies"][policy].get(section, {})
                    if rules:
                        cap_properties[key] = literal(
                            {
                                name: rule.get("capabilities", "existing reviewed privileged mode")
                                for name, rule in rules.items()
                            }
                        )
            name = exception_name(entry, policy)
            if not name not in names:
                raise AssertionError
            names.add(name)
            yield {
                "apiVersion": "policies.kyverno.io/v1",
                "kind": "PolicyException",
                "metadata": {"name": name, "namespace": catalog["exceptionNamespace"]},
                "spec": {
                    "policyRefs": [{"name": policy, "kind": "ValidatingPolicy"}],
                    "expiresAt": catalog["expiresAt"],
                    "reportResult": "skip",
                    "properties": {
                        "reason": entry["reason"],
                        "evidence": entry["evidence"],
                        "reviewed-on": entry.get("reviewedOn", catalog["reviewedOn"]),
                        "review-trigger": "repository/guard/startup/chart or ownership change",
                        "image-scope": (
                            "exact registry/repository; tags and sha256 digests may change"
                        ),
                        **cap_properties,
                    },
                    "matchConditions": [
                        {
                            "name": "exact-workload-and-approved-deviations",
                            "expression": expression(entry, policy),
                        }
                    ],
                },
            }


def main():
    """Generate narrowly matched CEL exceptions from a reviewed, explicit catalog."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = "# Generated by tools/kyverno/generate_exceptions.py; edit the reviewed catalog.\n"
    text += yaml.safe_dump_all(
        list(generate(json.loads(CATALOG.read_text()))), sort_keys=False, width=120
    )
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text() != text:
            raise SystemExit("Generated Kyverno exceptions are stale")
        print("Generated exception catalog is current")
    else:
        OUTPUT.write_text(text)


if __name__ == "__main__":
    main()
