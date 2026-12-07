"""Parse dependency manifests into {"dependencies": {name: spec}, ...}.

Every parser takes the file's text and returns a dict, or None when the
manifest is not one we know or cannot be read. A language with no parser here
simply has no dependency data; nothing else depends on it.
"""
import json
import re
from typing import Optional

import toml
import yaml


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
        elif manifest_name in ("build.gradle", "build.gradle.kts"):
            return _parse_gradle(content)
        elif manifest_name == "composer.json":
            return _parse_composer_json(content)
        elif manifest_name == "Gemfile":
            return _parse_gemfile(content)
        elif manifest_name == "Package.swift":
            return _parse_package_swift(content)
        elif manifest_name == "vcpkg.json":
            return _parse_vcpkg_json(content)
        elif manifest_name == "conanfile.txt":
            return _parse_conanfile_txt(content)
        elif manifest_name == "pubspec.yaml":
            return _parse_pubspec(content)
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


_GRADLE_DEP = re.compile(
    r"(?:implementation|api|compile|compileOnly|runtimeOnly|kapt|ksp|annotationProcessor|"
    r"testImplementation|testCompile|androidTestImplementation)"
    r"\s*\(?\s*[\"']([^:\"'\s]+):([^:\"'\s]+):([^\"'\s]+)[\"']"
)


def _parse_gradle(content: str) -> dict:
    """Groovy (`implementation 'g:a:v'`) and Kotlin (`implementation("g:a:v")`) DSL."""
    deps = {}
    for match in _GRADLE_DEP.finditer(content):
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


def _parse_gemfile(content: str) -> dict:
    deps = {}
    for match in re.finditer(r"^\s*gem\s+[\"']([^\"']+)[\"'](?:\s*,\s*[\"']([^\"']+)[\"'])?", content, re.MULTILINE):
        deps[match.group(1)] = match.group(2) or ""
    return {"dependencies": deps}


def _parse_package_swift(content: str) -> dict:
    deps = {}
    for match in re.finditer(r"\.package\s*\(\s*(?:name:\s*\"[^\"]*\"\s*,\s*)?url:\s*\"([^\"]+)\"\s*,\s*([^)]*)\)", content):
        url = match.group(1).rstrip("/")
        name = url.rsplit("/", 1)[-1].removesuffix(".git")
        deps[name] = " ".join(match.group(2).split())
    name = re.search(r"Package\s*\(\s*name:\s*\"([^\"]+)\"", content)
    return {"name": name.group(1) if name else None, "dependencies": deps}


def _parse_vcpkg_json(content: str) -> dict:
    data = json.loads(content)
    deps = {}
    for dep in data.get("dependencies", []):
        if isinstance(dep, str):
            deps[dep] = ""
        elif isinstance(dep, dict) and dep.get("name"):
            deps[dep["name"]] = dep.get("version>=", "")
    return {"name": data.get("name"), "version": data.get("version") or data.get("version-string"), "dependencies": deps}


def _parse_conanfile_txt(content: str) -> dict:
    deps = {}
    section = None
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if section in ("requires", "tool_requires", "build_requires") and line and not line.startswith("#"):
            name, _, version = line.partition("/")
            deps[name] = version
    return {"dependencies": deps}


def _parse_pubspec(content: str) -> dict:
    data = yaml.safe_load(content) or {}
    deps = {}
    for key in ("dependencies", "dev_dependencies"):
        for name, spec in (data.get(key) or {}).items():
            deps[name] = spec if isinstance(spec, str) else json.dumps(spec)
    return {"name": data.get("name"), "version": data.get("version"), "dependencies": deps}
