import hashlib
import json
import os
import tarfile
import time

proj = "/media/egox/42/PHONEWATCH_DS"
outdir = "/media/egox/42/DS_TEST/releases/numenor_stage1"
os.makedirs(outdir, exist_ok=True)

# List of files specifically changed/created in Stage 1
stage1_files = [
    "app/coverage.py",
    "app/incidents/model.py",
    "app/incidents/__init__.py",
    "app/incidents/adapter.py",
    "app/server.py",
    "app/main.py",
    "tests/test_stage1_coverage.py",
    "tests/test_stage1_incident_contract.py",
    "tests/test_stage1_server_api.py",
]

# Create tar
tar_path = f"{outdir}/release.tar"
with tarfile.open(tar_path, "w") as tar:
    for f in stage1_files:
        full_p = os.path.join(proj, f)
        if os.path.exists(full_p):
            tar.add(full_p, arcname=f)

# Compute manifest
manifest_path = f"{outdir}/MANIFEST.sha256"
manifest_lines = []
for f in stage1_files:
    full_p = os.path.join(proj, f)
    if os.path.exists(full_p):
        with open(full_p, "rb") as fp:
            h = hashlib.sha256(fp.read()).hexdigest()
        manifest_lines.append(f"{h}  {f}\n")

with open(manifest_path, "w") as fp:
    fp.writelines(manifest_lines)

# Release metadata
rel_meta = {
    "release": "stage1_reliable_foundation",
    "built": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    "managed_files": stage1_files,
    "rollback_target": open(f"{proj}/data/STAGE1_ROLLBACK_TARGET").read().strip(),
}
with open(f"{outdir}/RELEASE.json", "w") as fp:
    json.dump(rel_meta, fp, indent=2)

# Copy config_patch if exists
patch_src = f"{proj}/deploy/release/config_patch.py"
if os.path.exists(patch_src):
    import shutil
    shutil.copy2(patch_src, f"{outdir}/config_patch.py")

# Checksums
checksums = []
for fname in ("release.tar", "MANIFEST.sha256", "RELEASE.json"):
    p = os.path.join(outdir, fname)
    with open(p, "rb") as fp:
        checksums.append(f"{hashlib.sha256(fp.read()).hexdigest()}  {fname}\n")

with open(f"{outdir}/CHECKSUMS", "w") as fp:
    fp.writelines(checksums)

print(f"Stage 1 release staged successfully at: {outdir}")
print(f"Files included: {len(stage1_files)}")
