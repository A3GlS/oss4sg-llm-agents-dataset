#!/usr/bin/env python3
"""Download and verify a pinned Ubuntu Minimal guest image inside a Slurm step."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import urllib.request
import uuid


PROJECT = Path("/opt/oss4sg-study")
SCRATCH = Path("/opt/oss4sg-study/agent-vm")
BUILD = "20261001"
BASE_URL = "https://cloud-images.ubuntu.com/minimal/releases/noble/release-" + BUILD + "/"
IMAGE_NAME = "ubuntu-24.04-minimal-cloudimg-amd64.img"
IMAGE_SHA256 = "a8eb6570f87a941f3de2e000c046b9367f8ab1423756a94830d454fae8ad80ff"
MANIFEST_NAME = "ubuntu-24.04-minimal-cloudimg-amd64.manifest"
MANIFEST_SHA256 = "7d19e01b7855b4d5eb7cd3a63ea0bc65ce6dd7012b85a0cfe070aad586692adb"
RPM_NAME = "qemu-img-6.2.0-53.module+el8.10.0+40076+c1171059.6.x86_64.rpm"
RPM_URL = "https://dl.rockylinux.org/pub/rocky/8/AppStream/x86_64/os/Packages/q/" + RPM_NAME
RPM_SHA256 = "7a7cb5dad17008f08020edc3566f76bef050a551f96a1fbf67c6f4421d581c26"


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url, destination, expected=None):
    if destination.exists() and (expected is None or sha256(destination) == expected):
        return
    temporary = destination.with_suffix(destination.suffix + ".part")
    with urllib.request.urlopen(url, timeout=90) as response, temporary.open("wb") as output:
        for chunk in iter(lambda: response.read(1024 * 1024), b""):
            output.write(chunk)
    if expected and sha256(temporary) != expected:
        raise RuntimeError("SHA256 mismatch: " + str(temporary))
    temporary.replace(destination)
    print("Downloaded " + destination.name, flush=True)


def run(argv, env=None):
    result = subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=True, check=True)
    return result.stdout


def boot_layout(qemu_img, image, scratch, env):
    sample = scratch / ("ubuntu-minimal-" + BUILD + "-boot-sample.raw")
    try:
        run([str(qemu_img), "dd", "-f", "qcow2", "-O", "raw", "bs=512", "count=12288",
             "if=" + str(image), "of=" + str(sample)], env)
        data = sample.read_bytes()
    finally:
        sample.unlink(missing_ok=True)
    if data[512:520] != b"EFI PART":
        raise RuntimeError("Guest image has no primary GPT header")
    table_lba, count, entry_size = struct.unpack_from("<QII", data, 512 + 72)
    partitions = []
    for index in range(count):
        offset = table_lba * 512 + index * entry_size
        entry = data[offset:offset + entry_size]
        if not any(entry[:16]):
            continue
        first, last = struct.unpack_from("<QQ", entry, 32)
        partitions.append({"number": index + 1, "type_guid": str(uuid.UUID(bytes_le=entry[:16])),
                           "first_lba": first, "last_lba": last,
                           "name": entry[56:128].decode("utf-16-le").rstrip("\0")})
    bios_guid = "21686148-6449-6e6f-744e-656564454649"
    bios_partition = next((p for p in partitions if p["type_guid"] == bios_guid), None)
    bios_core_nonzero = bool(bios_partition and any(data[bios_partition["first_lba"] * 512:
                                                       (bios_partition["last_lba"] + 1) * 512]))
    return {"gpt": True, "mbr_signature": data[510:512].hex(),
            "mbr_boot_code_nonzero": any(data[:440]), "bios_boot_partition": bios_partition,
            "bios_core_nonzero": bios_core_nonzero, "partitions": partitions,
            "bios_compatible_inferred": bool(bios_partition and bios_core_nonzero and any(data[:440])),
            "note": "Boot structures inspected; actual guest boot is validated by the VM launcher."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch-root", type=Path, default=SCRATCH)
    parser.add_argument("--project-root", type=Path, default=PROJECT)
    args = parser.parse_args()
    if not os.environ.get("SLURM_JOB_ID"):
        raise SystemExit("Run this provisioning helper inside an explicit Slurm step.")
    scratch, project = args.scratch_root, args.project_root
    scratch.mkdir(parents=True, exist_ok=True)
    image = scratch / ("ubuntu-24.04-minimal-cloudimg-amd64-" + BUILD + ".img")
    manifest = scratch / ("ubuntu-24.04-minimal-cloudimg-amd64-" + BUILD + ".manifest")
    checksums = scratch / ("SHA256SUMS-ubuntu-minimal-" + BUILD)
    download(BASE_URL + "SHA256SUMS", checksums)
    sums = {line.split()[1].lstrip("*"): line.split()[0] for line in checksums.read_text().splitlines()}
    if sums.get(IMAGE_NAME) != IMAGE_SHA256 or sums.get(MANIFEST_NAME) != MANIFEST_SHA256:
        raise RuntimeError("Official checksum manifest differs from the pinned build")
    download(BASE_URL + MANIFEST_NAME, manifest, MANIFEST_SHA256)
    download(BASE_URL + IMAGE_NAME, image, IMAGE_SHA256)
    qemu_root = scratch / "qemu-root"
    utility_root = scratch / "qemu-img-root"
    package = scratch / RPM_NAME
    download(RPM_URL, package, RPM_SHA256)
    utility_root.mkdir(parents=True, exist_ok=True)
    qemu_img = utility_root / "usr/bin/qemu-img"
    if not qemu_img.exists():
        rpm2cpio = subprocess.Popen(["/usr/bin/rpm2cpio", str(package)], stdout=subprocess.PIPE)
        extraction = subprocess.run(["/usr/bin/cpio", "-idm", "--quiet"], stdin=rpm2cpio.stdout,
                                    cwd=utility_root, check=False)
        rpm2cpio.stdout.close()
        if extraction.returncode or rpm2cpio.wait():
            raise RuntimeError("Could not extract qemu-img RPM")
    env = os.environ.copy()
    env.pop("LD_PRELOAD", None)
    env["LD_LIBRARY_PATH"] = str(qemu_root / "usr/lib64")
    env["QEMU_MODULE_DIR"] = str(qemu_root / "usr/lib64/qemu-kvm")
    info = json.loads(run([str(qemu_img), "info", "--output=json", str(image)], env))
    record = {"host": socket.getfqdn(), "slurm_job_id": os.environ["SLURM_JOB_ID"],
              "distribution": "Ubuntu Minimal 24.04 LTS", "architecture": "amd64", "build": BUILD,
              "image_path": str(image), "image_url": BASE_URL + IMAGE_NAME,
              "image_bytes": image.stat().st_size, "sha256": sha256(image), "sha256_verified": True,
              "checksum_manifest_path": str(checksums), "checksum_manifest_url": BASE_URL + "SHA256SUMS",
              "package_manifest_path": str(manifest), "package_manifest_sha256": sha256(manifest),
              "qemu_img_path": str(qemu_img), "qemu_img_version": run([str(qemu_img), "--version"], env).strip(),
              "qemu_img_rpm": {"path": str(package), "url": RPM_URL, "bytes": package.stat().st_size,
                               "sha256": sha256(package)},
              "runtime_environment": {"LD_LIBRARY_PATH": env["LD_LIBRARY_PATH"],
                                      "QEMU_MODULE_DIR": env["QEMU_MODULE_DIR"], "clear_variables": ["LD_PRELOAD"]},
              "image_info": info, "boot_layout": boot_layout(qemu_img, image, scratch, env)}
    destination = project / "output/agent-vm/ubuntu-minimal-provision.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, indent=2), flush=True)


if __name__ == "__main__":
    main()
