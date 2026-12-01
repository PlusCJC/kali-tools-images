"""Remove the images, containers and local artifacts this project created."""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from .registry import ROOT


PREFIX = "kali-tool-images"
LOCAL_ARTIFACTS = ("releases", "inventory", "docs/TOOLS.md")


def docker(*args, capture=False, check=True):
    command = ["docker", *args]
    result = subprocess.run(command, check=check, text=True, stdout=subprocess.PIPE if capture else None)
    return result.stdout


def parse_containers(output):
    """Keep containers whose image tag belongs to this project."""
    rows = (line.split("\t", 1) for line in output.splitlines() if "\t" in line)
    return [(container_id, image) for container_id, image in rows if image.startswith(f"{PREFIX}:")]


def parse_images(output):
    """Keep image references this project produced, including candidates."""
    rows = (line.split("\t", 1) for line in output.splitlines() if "\t" in line)
    return [(reference, image_id) for reference, image_id in rows if reference.startswith(f"{PREFIX}:")]


def project_containers():
    return parse_containers(docker("ps", "--all", "--format", "{{.ID}}\t{{.Image}}", capture=True))


def project_images():
    return parse_images(docker("images", "--format", "{{.Repository}}:{{.Tag}}\t{{.ID}}", capture=True))


def local_artifacts():
    return [ROOT / name for name in LOCAL_ARTIFACTS if (ROOT / name).exists()] + sorted(
        ROOT.glob("locks/*.candidate.json")
    )


def remove(path, dry_run):
    print(f"  {'[dry-run] ' if dry_run else ''}{path.relative_to(ROOT)}")
    if dry_run:
        return
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def uninstall(dry_run=False, with_cache=False, with_local=False):
    containers = project_containers()
    images = project_images()
    print(f"containers: {len(containers)}")
    for container_id, image in containers:
        print(f"  {'[dry-run] ' if dry_run else ''}{container_id[:12]} {image}")
        if not dry_run:
            docker("rm", "--force", container_id, capture=True, check=False)
    print(f"images: {len(images)}")
    for reference, image_id in images:
        print(f"  {'[dry-run] ' if dry_run else ''}{reference} {image_id[:12]}")
        if not dry_run:
            docker("rmi", reference, check=False)
    if with_local:
        artifacts = local_artifacts()
        print(f"local artifacts: {len(artifacts)}")
        for path in artifacts:
            remove(path, dry_run)
    if with_cache:
        print(f"build cache: {'would prune' if dry_run else 'pruning'} the shared BuildKit cache")
        if not dry_run:
            docker("builder", "prune", "--force")
    print("uninstall complete" if not dry_run else "dry run complete")


def main():
    parser = argparse.ArgumentParser(prog="kali-clean", description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="list what would be removed")
    parser.add_argument("--with-cache", action="store_true", help="also prune the shared BuildKit cache")
    parser.add_argument("--with-local", action="store_true", help="also delete local build artifacts")
    args = parser.parse_args()
    try:
        uninstall(dry_run=args.dry_run, with_cache=args.with_cache, with_local=args.with_local)
    except (OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"uninstall: {error}\n")


if __name__ == "__main__":
    main()
