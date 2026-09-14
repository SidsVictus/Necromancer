import json
import re
import toml
import yaml
from typing import Optional


def parse_dependencies(manifest_name: str, content: str) -> Optional[dict]:
    try:
        if manifest_name == "package.json":
            return _parse_package_json(content)
        elif manifest_name in ("requirements.txt", "pyproject.toml"):
            return _parse_python_deps(manifest_name, content)
        elif manifest_name == "Cargo.toml":
            return _parse_cargo_toml(content)
        elif manifest_name == "go.mod":
            return _parse_go_mod(content)
        elif manifest_name == "pom.xml":
            return _parse_pom_xml(content)
        elif manifest_name == "build.gradle":
            return _parse_gradle(content)
        elif manifest_name == "composer.json":
            return _parse_composer_json(content)
    except Exception:
        pass
    return None


def _parse_package_json(content: str) -> dict:
    data = json.loads(content)
    deps = {}
    deps.update(data.get("dependencies", {}))
    deps.update(data.get("devDependencies", {}))
    deps.update(data.get("peerDependencies", {}))
    return {
        "name": data.get("name"),
        "version": data.get("version"),
        "dependencies": deps,
        "scripts": data.get("scripts", {}),
    }


def _parse_python_deps(manifest_name: str, content: str) -> dict:
    if manifest_name == "requirements.txt":
        deps = {}
        for line in content.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                match = re.match(r"^([A-Za-z0-9_.-]+)", line)
                if match:
                    deps[match.group(1)] = line
        return {"dependencies": deps}
    else:  # pyproject.toml
        data = toml.loads(content)
        deps = {}
        project = data.get("project", {})
        for dep in project.get("dependencies", []):
            match = re.match(r"^([A-Za-z0-9_.-]+)", dep)
            if match:
                deps[match.group(1)] = dep
        optional = project.get("optional-dependencies", {})
        for extra, extra_deps in optional.items():
            for dep in extra_deps:
                match = re.match(r"^([A-Za-z0-9_.-]+)", dep)
                if match:
                    deps[match.group(1)] = dep
        return {"name": project.get("name"), "version": project.get("version"), "dependencies": deps}


def _parse_cargo_toml(content: str) -> dict:
    data = toml.loads(content)
    deps = {}
    deps.update(data.get("dependencies", {}))
    deps.update(data.get("dev-dependencies", {}))
    return {
        "name": data.get("package", {}).get("name"),
        "version": data.get("package", {}).get("version"),
        "dependencies": deps,
    }


def _parse_go_mod(content: str) -> dict:
    deps = {}
    in_require_block = False
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("require ("):
            in_require_block = True
            continue
        if in_require_block and line == ")":
            in_require_block = False
            continue
        if in_require_block:
            parts = line.split()
            if len(parts) >= 2:
                deps[parts[0]] = parts[1]
        elif line.startswith("require "):
            parts = line.split()
            if len(parts) >= 3:
                deps[parts[1]] = parts[2]
    return {"dependencies": deps}


def _parse_pom_xml(content: str) -> dict:
    deps = {}
    for match in re.finditer(r"<artifactId>([^<]+)</artifactId>\s*<version>([^<]+)</version>", content):
        deps[match.group(1)] = match.group(2)
    return {"dependencies": deps}


def _parse_gradle(content: str) -> dict:
    deps = {}
    for match in re.finditer(r"(?:implementation|api|compile|testImplementation|testCompile)\s+[\"']([^:]+):([^:]+):([^\"']+)[\"']", content):
        deps[f"{match.group(1)}:{match.group(2)}"] = match.group(3)
    return {"dependencies": deps}


def _parse_composer_json(content: str) -> dict:
    data = json.loads(content)
    deps = {}
    deps.update(data.get("require", {}))
    deps.update(data.get("require-dev", {}))
    return {
        "name": data.get("name"),
        "version": data.get("version"),
        "dependencies": deps,
    }