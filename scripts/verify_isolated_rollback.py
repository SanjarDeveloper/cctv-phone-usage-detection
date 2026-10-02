"""Test rollback in an isolated copy without touching production data."""
import os
import shutil
import subprocess
import tarfile

proj = "/app" if os.path.exists("/app/data/STAGE1_ROLLBACK_TARGET") else "/media/egox/42/PHONEWATCH_DS"
bk_dir = open(f"{proj}/data/STAGE1_ROLLBACK_TARGET").read().strip()
if proj == "/app" and bk_dir.startswith("/media/egox/42/PHONEWATCH_DS"):
    bk_dir = bk_dir.replace("/media/egox/42/PHONEWATCH_DS", "/app")
bk_tar = f"{bk_dir}/code_stage1.tgz"

test_dir = "/tmp/isolated_rollback_test"
if os.path.exists(test_dir):
    shutil.rmtree(test_dir)
os.makedirs(test_dir)

print(f"1. Reading baseline backup archive: {bk_tar}")
with tarfile.open(bk_tar, "r:gz") as tar:
    bk_names = {m.name.lstrip("./") for m in tar.getmembers()}
    tar.extractall(test_dir)

# Simulate applying Stage 1 files
stage1_manifest = f"/media/egox/42/DS_TEST/releases/numenor_stage1/MANIFEST.sha256"
with open(stage1_manifest) as f:
    added_files = [line.strip().split()[-1] for line in f if line.strip()]

print(f"2. Simulating Stage 1 deployment with {len(added_files)} files...")
for rel in added_files:
    src_p = os.path.join(proj, rel)
    dst_p = os.path.join(test_dir, rel)
    os.makedirs(os.path.dirname(dst_p), exist_ok=True)
    if os.path.exists(src_p):
        shutil.copy2(src_p, dst_p)

# Verify added files exist in simulated test environment
for rel in added_files:
    assert os.path.exists(os.path.join(test_dir, rel)), f"Failed to simulate {rel}"
print("   Simulation confirmed: Stage 1 files present in test dir.")

# Execute Rollback on test environment
print("3. Executing isolated rollback...")
# Step A: Delete files added by the release manifest that were not in baseline
for rel in added_files:
    if rel not in bk_names:
        p = os.path.join(test_dir, rel)
        if os.path.exists(p):
            os.remove(p)
            print(f"   Removed release-added file: {rel}")

# Step B: Restore modified files from backup
with tarfile.open(bk_tar, "r:gz") as tar:
    tar.extractall(test_dir)

# Verify clean state
for rel in added_files:
    if rel not in bk_names:
        assert not os.path.exists(os.path.join(test_dir, rel)), f"Rollback failed: {rel} still present!"

print("4. Rollback verified successfully in isolated copy!")
shutil.rmtree(test_dir)
print("5. Test directory cleaned up.")
