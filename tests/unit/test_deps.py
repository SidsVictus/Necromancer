"""Unit tests for utils/deps.py."""
import pytest
from necromancer.utils.deps import (
    parse_dependencies,
    _parse_package_json,
    _parse_python_deps,
    _parse_cargo_toml,
    _parse_go_mod,
    _parse_pom_xml,
    _parse_gradle,
    _parse_composer_json,
)


class TestPackageJson:
    def test_basic_package_json(self):
        content = '{"name": "my-app", "version": "1.0.0", "dependencies": {"react": "^18.0.0"}, "devDependencies": {"jest": "^29.0.0"}}'
        result = _parse_package_json(content)
        assert result["name"] == "my-app"
        assert result["version"] == "1.0.0"
        assert "react" in result["dependencies"]
        assert "jest" in result["dependencies"]

    def test_package_json_with_peer_deps(self):
        content = '{"peerDependencies": {"react": ">=16.0.0"}}'
        result = _parse_package_json(content)
        assert "react" in result["dependencies"]

    def test_package_json_empty(self):
        content = '{"name": "empty"}'
        result = _parse_package_json(content)
        assert result["dependencies"] == {}


class TestPythonDeps:
    def test_requirements_txt(self):
        content = "requests>=2.28.0\nflask==2.3.0\n# comment\npytest"
        result = _parse_python_deps("requirements.txt", content)
        assert "requests" in result["dependencies"]
        assert "flask" in result["dependencies"]
        assert "pytest" in result["dependencies"]

    def test_requirements_txt_with_extras(self):
        content = "requests[security]>=2.28.0"
        result = _parse_python_deps("requirements.txt", content)
        assert "requests" in result["dependencies"]

    def test_pyproject_toml(self):
        content = """
[project]
name = "myproject"
version = "0.1.0"
dependencies = ["httpx>=0.27", "pydantic>=2.0"]

[project.optional-dependencies]
dev = ["pytest>=8.0"]
"""
        result = _parse_python_deps("pyproject.toml", content)
        assert result["name"] == "myproject"
        assert "httpx" in result["dependencies"]
        assert "pytest" in result["dependencies"]


class TestCargoToml:
    def test_cargo_toml(self):
        content = """
[package]
name = "my-crate"
version = "0.1.0"

[dependencies]
serde = "1.0"
tokio = { version = "1.0", features = ["full"] }

[dev-dependencies]
assert_cmd = "2.0"
"""
        result = _parse_cargo_toml(content)
        assert result["name"] == "my-crate"
        assert "serde" in result["dependencies"]
        assert "assert_cmd" in result["dependencies"]


class TestGoMod:
    def test_go_mod(self):
        content = """
module github.com/user/repo

go 1.21

require (
    github.com/pkg/errors v0.9.0
    github.com/stretchr/testify v1.8.0
)
"""
        result = _parse_go_mod(content)
        assert "github.com/pkg/errors" in result["dependencies"]
        assert "github.com/stretchr/testify" in result["dependencies"]


class TestPomXml:
    def test_pom_xml(self):
        content = """
<project>
    <dependencies>
        <dependency>
            <groupId>org.springframework</groupId>
            <artifactId>spring-core</artifactId>
            <version>5.3.0</version>
        </dependency>
    </dependencies>
</project>
"""
        result = _parse_pom_xml(content)
        assert "spring-core" in result["dependencies"]


class TestGradle:
    def test_gradle(self):
        content = """
dependencies {
    implementation 'com.google.guava:guava:31.0-jre'
    testImplementation 'junit:junit:4.13.2'
}
"""
        result = _parse_gradle(content)
        assert "com.google.guava:guava" in result["dependencies"]
        assert "junit:junit" in result["dependencies"]


class TestComposerJson:
    def test_composer_json(self):
        content = '{"name": "vendor/package", "require": {"php": ">=8.0"}, "require-dev": {"phpunit/phpunit": "^10.0"}}'
        result = _parse_composer_json(content)
        assert result["name"] == "vendor/package"
        assert "php" in result["dependencies"]
        assert "phpunit/phpunit" in result["dependencies"]


class TestParseDependencies:
    def test_dispatches_to_correct_parser(self):
        content = '{"name": "test", "dependencies": {"lodash": "^4.0.0"}}'
        result = parse_dependencies("package.json", content)
        assert result is not None
        assert "lodash" in result["dependencies"]

    def test_unknown_manifest_returns_none(self):
        result = parse_dependencies("unknown.file", "content")
        assert result is None

    def test_invalid_content_returns_none(self):
        result = parse_dependencies("package.json", "not json")
        assert result is None


class TestNewManifests:
    def test_gradle_kotlin_dsl(self):
        content = 'dependencies {\n    implementation("io.ktor:ktor-server-core:2.3.4")\n    testImplementation(kotlin("test"))\n}'
        result = parse_dependencies("build.gradle.kts", content)
        assert result["dependencies"] == {"io.ktor:ktor-server-core": "2.3.4"}

    def test_gemfile(self):
        content = "source 'https://rubygems.org'\ngem 'rails', '~> 7.0'\ngem \"pg\"\n"
        result = parse_dependencies("Gemfile", content)
        assert result["dependencies"] == {"rails": "~> 7.0", "pg": ""}

    def test_package_swift(self):
        content = '''let package = Package(
    name: "Tool",
    dependencies: [
        .package(url: "https://github.com/apple/swift-argument-parser.git", from: "1.2.0"),
    ]
)'''
        result = parse_dependencies("Package.swift", content)
        assert result["name"] == "Tool"
        assert "swift-argument-parser" in result["dependencies"]

    def test_vcpkg_json(self):
        content = '{"name": "app", "dependencies": ["fmt", {"name": "boost-asio", "version>=": "1.80"}]}'
        result = parse_dependencies("vcpkg.json", content)
        assert result["dependencies"] == {"fmt": "", "boost-asio": "1.80"}

    def test_conanfile_txt(self):
        content = "[requires]\nzlib/1.2.13\nfmt/10.0.0\n\n[generators]\nCMakeDeps\n"
        result = parse_dependencies("conanfile.txt", content)
        assert result["dependencies"] == {"zlib": "1.2.13", "fmt": "10.0.0"}

    def test_pubspec(self):
        content = "name: app\ndependencies:\n  http: ^1.0.0\n  flutter:\n    sdk: flutter\n"
        result = parse_dependencies("pubspec.yaml", content)
        assert result["dependencies"]["http"] == "^1.0.0"
