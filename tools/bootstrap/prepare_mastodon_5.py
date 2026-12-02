"""Prepare Mastodon 5 maintenance artifacts offline; never contact the cluster."""

import argparse
import copy
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
STREAMING = (
    "harbor.andreybondarenko.com/github/mastodon/mastodon-streaming:v5.0.0"
    "@sha256:e98c09cd31801742ef7ec0ffd3ef2ffe62aae21bbbab773a45ba0f828758cb73"
)


def build_job(source_ref):
    """Reuse the signed AMD64 builder, pinned to a published Dockerfiles commit."""
    if not re.fullmatch(r"[0-9a-f]{40}", source_ref):
        raise ValueError("Dockerfiles source must be a full published commit SHA")
    cron = yaml.safe_load(
        (ROOT / "image-builder/cron-job-podman-builder.yaml").read_text()
    )
    spec = copy.deepcopy(cron["spec"]["jobTemplate"]["spec"])
    pod = spec["template"]["spec"]
    checkout = next(c for c in pod["initContainers"] if c["name"] == "checkout")
    checkout["resources"] = {
        "requests": {"cpu": "10m", "memory": "32Mi"},
        "limits": {"memory": "128Mi"},
    }
    checkout["args"] = [
        "--ref=" + source_ref if a.startswith("--ref=") else a for a in checkout["args"]
    ]
    build = next(c for c in pod["containers"] if c["name"] == "build")
    assert build["args"][0].count("exec ./build.sh") == 1
    build["args"][0] = build["args"][0].replace(
        "exec ./build.sh", "exec ./build.sh mastodon"
    )
    build["env"].append({"name": "TAG", "value": "v5.0.0-" + source_ref[:12]})
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": "mastodon-500-build-" + source_ref[:12],
            "namespace": "image-builder",
        },
        "spec": spec,
    }


def candidate(image):
    """Generate a downtime candidate, leaving all tracked runtime sources unchanged."""
    if not re.fullmatch(
        r"harbor\.andreybondarenko\.com/library/mastodon:"
        r"v5\.0\.0-[0-9a-f]{12}@sha256:[0-9a-f]{64}",
        image,
    ):
        raise ValueError("Expected the signed v5.0.0 build tag and verified digest")
    native = ROOT / "mastodon/native"
    web = yaml.safe_load((native / "deployment-mastodon-web.yaml").read_text())
    old = web["spec"]["template"]["spec"]["containers"][0]["image"]
    documents = {}
    for path in native.glob("*.yaml"):
        doc = yaml.safe_load(path.read_text())
        if doc["kind"] == "Deployment":
            pod = doc["spec"]["template"]["spec"]
            for container in pod["containers"] + pod.get("initContainers", []):
                if container["image"] == old:
                    container["image"] = image
                elif container["name"] == "mastodon-streaming":
                    container["image"] = STREAMING
                if container["name"] == "migrate-schema":
                    for entry in container["env"]:
                        if entry["name"] == "MASTODON_ALLOW_PENDING_MIGRATIONS":
                            entry["value"] = "true"
        documents["native/" + path.name] = doc
    spam_path = ROOT / "mastodon/cron-job-spam-list-sync.yaml"
    spam = yaml.safe_load(spam_path.read_text())
    for container in spam["spec"]["jobTemplate"]["spec"]["template"]["spec"][
        "containers"
    ]:
        if container["image"] == old:
            container["image"] = image
    documents[spam_path.name] = spam
    return documents


def main():
    """Write into a new directory so an existing artifact cannot be overwritten."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dockerfiles-ref", help="Emit a build Job only")
    mode.add_argument("--image", help="Emit inactive runtime candidate only")
    args = parser.parse_args()
    documents = (
        {"build-job.yaml": build_job(args.dockerfiles_ref)}
        if args.dockerfiles_ref
        else candidate(args.image)
    )
    output = args.output.resolve()
    if output.is_relative_to(ROOT):
        parser.error("Output must be outside the repository, e.g. /tmp/mastodon-5")
    output.mkdir(parents=True, exist_ok=False)
    for name, document in documents.items():
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(yaml.safe_dump(document, sort_keys=False))
    print(f"Prepared {len(documents)} inactive artifacts in {output}")


if __name__ == "__main__":
    main()
