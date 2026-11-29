"""Read-only comparison of actual Java runtimes and embedded BenchBase commits.

Does not build, start BenchBase, connect to Docker, or read connection passwords.
Run inside the Ubuntu environment which will run the benchmarks.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import zipfile


JAVA_KEYS = ("java.runtime.version", "java.vendor", "java.vm.name", "os.arch")


def java_info(executable):
    resolved = shutil.which(str(Path(executable).expanduser()))
    if not resolved:
        raise ValueError(f"Java executable not found: {executable}")
    result = subprocess.run([resolved, "-XshowSettings:properties", "-version"],
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=20)
    if result.returncode:
        raise ValueError(f"Java version probe failed: {resolved}")
    properties = {}
    for line in (result.stdout + result.stderr).splitlines():
        match = re.match(r"\s*([\w.]+)\s*=\s*(.*?)\s*$", line)
        if match:
            properties[match[1]] = match[2]
    required = JAVA_KEYS + ("java.specification.version",)
    if any(not properties.get(key) for key in required):
        raise ValueError("Java version probe did not return required runtime properties")
    version = properties["java.specification.version"].removeprefix("1.")
    return {"executable": str(Path(resolved).resolve()),
            "major": int(version), **{key: properties[key] for key in JAVA_KEYS}}


def jar_info(distribution, engine):
    distribution = Path(distribution).expanduser().resolve()
    jar = distribution / "benchbase.jar"
    for path in (jar, distribution / "config/plugin.xml",
                 distribution / "config" / engine / "sample_smallbank_config.xml"):
        if not path.is_file():
            raise ValueError(f"Missing distribution file: {path}")
    with zipfile.ZipFile(jar) as archive:
        if "git.properties" not in archive.namelist():
            raise ValueError(f"No embedded root git.properties in {jar}")
        properties = {}
        for line in archive.read("git.properties").decode("utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith(("#", "!")):
                key, value = line.split("=", 1)
                properties[key.strip()] = value.strip()
        commit = properties.get("git.commit.id.full", "")
        if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
            raise ValueError(f"Missing full embedded BenchBase commit in {jar}")
        if properties.get("git.dirty", "").lower() == "true":
            raise ValueError(f"BenchBase JAR reports a dirty source tree: {jar}")
        max_class_major = 0
        for name in archive.namelist():
            # Multi-release classes are selected by the JVM; compare base classes only.
            if name.endswith(".class") and not name.startswith("META-INF/versions/"):
                with archive.open(name) as stream:
                    header = stream.read(8)
                if len(header) != 8 or header[:4] != b"\xca\xfe\xba\xbe":
                    raise ValueError(f"Invalid class header in {jar}: {name}")
                max_class_major = max(max_class_major, int.from_bytes(header[6:8], "big"))
    digest = hashlib.sha256()
    with jar.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if max_class_major == 0:
        raise ValueError(f"No base Java classes found in {jar}")
    return {"jar": str(jar), "jar_sha256": digest.hexdigest(),
            "embedded_commit": commit.lower(), "max_base_class_major": max_class_major,
            "source_dirty_metadata": properties.get("git.dirty", "unknown")}


def compare(postgres, mysql):
    problems = []
    if postgres["build"]["embedded_commit"] != mysql["build"]["embedded_commit"]:
        problems.append("benchbase_commit_mismatch")
    if any(postgres["java"][key] != mysql["java"][key] for key in JAVA_KEYS):
        problems.append("java_runtime_mismatch")
    for engine, entry in (("postgres", postgres), ("mysql", mysql)):
        if entry["build"]["max_base_class_major"] > entry["java"]["major"] + 44:
            problems.append(engine + "_java_too_old")
    return {"gate": "embedded_commit_and_runtime_only", "passed": not problems,
            "problems": problems, "postgres": postgres, "mysql": mysql,
            "benchmark_ready": False,
            "limitations": ["Does not prove dependency equality or source reproducibility",
                            "Does not execute BenchBase; JDBC/dependency compatibility still needs validation",
                            "Use these exact Java executables for subsequent runs",
                            "Different DBMS distribution JAR hashes are expected"]}


def main():
    base = Path.home() / "database-recovery/dist"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-dist", type=Path, default=base / "postgres/benchbase-postgres")
    parser.add_argument("--mysql-dist", type=Path, default=base / "mysql/benchbase-mysql")
    parser.add_argument("--pg-java", default=os.environ.get("JAVA_BIN", "java"))
    parser.add_argument("--mysql-java", default=os.environ.get("JAVA_BIN", "java"))
    args = parser.parse_args()
    try:
        postgres = {"java": java_info(args.pg_java), "build": jar_info(args.pg_dist, "postgres")}
        mysql = {"java": java_info(args.mysql_java), "build": jar_info(args.mysql_dist, "mysql")}
        report = compare(postgres, mysql)
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.TimeoutExpired) as error:
        print(json.dumps({"passed": False, "error": str(error)}))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
