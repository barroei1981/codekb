"""Package names a repository publishes and requires, read from its manifest files.

Names carry their ecosystem, so an npm package never matches a Python one of the same name.
"""

import configparser
import json
import logging
import re
import tomllib
from collections.abc import Iterator
from pathlib import PurePosixPath
from xml.etree import ElementTree

logger = logging.getLogger(__name__)

_FILE_NAMES = frozenset(
    {"package.json", "pyproject.toml", "setup.cfg", "pom.xml", "build.gradle",
     "build.gradle.kts", "go.mod", "Gemfile"}
)
_SUFFIXES = (".gemspec", ".csproj")
_REQUIREMENT_NAME = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_GRADLE_DEPENDENCY = re.compile(r"""["']([\w.-]+):([\w.-]+):[^"'\s]*["']""")
_GRADLE_GROUP = re.compile(r"""^\s*group\s*=?\s*["']([\w.-]+)["']""", re.MULTILINE)

Named = Iterator[tuple[bool, str]]  # (published, name)


def is_manifest(path: str) -> bool:
    name = PurePosixPath(path).name
    return name in _FILE_NAMES or name.endswith(_SUFFIXES)


def _pypi(name: str) -> str:
    return "pypi:" + re.sub(r"[-_.]+", "-", name).lower()


def _requirements(lines: list[str]) -> Named:
    for line in lines:
        if match := _REQUIREMENT_NAME.match(line):
            yield False, _pypi(match[1])


def _package_json(path: PurePosixPath, text: str) -> Named:
    manifest = json.loads(text)
    if manifest.get("name"):
        yield True, f"npm:{manifest['name']}"
    for section in ("dependencies", "devDependencies", "peerDependencies"):
        for name in manifest.get(section) or {}:
            yield False, f"npm:{name}"


def _pyproject(path: PurePosixPath, text: str) -> Named:
    manifest = tomllib.loads(text)
    project = manifest.get("project", {})
    poetry = manifest.get("tool", {}).get("poetry", {})
    if name := project.get("name") or poetry.get("name"):
        yield True, _pypi(name)
    yield from _requirements(project.get("dependencies", []))
    for name in poetry.get("dependencies", {}):
        if name != "python":
            yield False, _pypi(name)


def _setup_cfg(path: PurePosixPath, text: str) -> Named:
    manifest = configparser.ConfigParser(interpolation=None)
    manifest.read_string(text)
    if name := manifest.get("metadata", "name", fallback=None):
        yield True, _pypi(name)
    yield from _requirements(
        manifest.get("options", "install_requires", fallback="").splitlines()
    )


def _xml(text: str) -> ElementTree.Element:
    # A repository is untrusted: without a document type no entity can be declared.
    if "<!DOCTYPE" in text:
        raise ValueError("document type declarations are not read")
    root = ElementTree.fromstring(text)
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    return root


def _pom(path: PurePosixPath, text: str) -> Named:
    root = _xml(text)
    group = root.findtext("groupId") or root.findtext("parent/groupId")
    if group and (artifact := root.findtext("artifactId")):
        yield True, f"maven:{group}:{artifact}"
    for dependency in root.iter("dependency"):
        yield False, (
            f"maven:{dependency.findtext('groupId')}:{dependency.findtext('artifactId')}"
        )


def _gradle(path: PurePosixPath, text: str) -> Named:
    # The artifact is named by the project directory; one at the root has no name to read here.
    if (group := _GRADLE_GROUP.search(text)) and path.parent.name:
        yield True, f"maven:{group[1]}:{path.parent.name}"
    for group_id, artifact in _GRADLE_DEPENDENCY.findall(text):
        yield False, f"maven:{group_id}:{artifact}"


def _go_mod(path: PurePosixPath, text: str) -> Named:
    if module := re.search(r"^module\s+(\S+)", text, re.MULTILINE):
        yield True, f"go:{module[1]}"
    blocks = "\n".join(re.findall(r"^require\s*\((.*?)^\)", text, re.MULTILINE | re.DOTALL))
    single = "\n".join(re.findall(r"^require\s+([^(\s]\S*)", text, re.MULTILINE))
    for name in re.findall(r"^\s*([\w.-]+\.[\w./~-]+)", f"{blocks}\n{single}", re.MULTILINE):
        yield False, f"go:{name}"


def _ruby(path: PurePosixPath, text: str) -> Named:
    if path.name.endswith(".gemspec"):
        if name := re.search(r"""\.name\s*=\s*["']([\w.-]+)["']""", text):
            yield True, f"gem:{name[1]}"
    for name in re.findall(
        r"""^\s*(?:gem|\w+\.add(?:_runtime|_development)?_dependency)[\s(]+["']([\w.-]+)["']""",
        text,
        re.MULTILINE,
    ):
        yield False, f"gem:{name}"


def _csproj(path: PurePosixPath, text: str) -> Named:
    root = _xml(text)
    declared = next(
        (e.text for tag in ("PackageId", "AssemblyName") for e in root.iter(tag) if e.text), None
    )
    yield True, f"nuget:{(declared or path.stem).lower()}"
    for reference in root.iter("PackageReference"):
        if name := reference.get("Include"):
            yield False, f"nuget:{name.lower()}"


_READERS = {
    "package.json": _package_json,
    "pyproject.toml": _pyproject,
    "setup.cfg": _setup_cfg,
    "pom.xml": _pom,
    "build.gradle": _gradle,
    "build.gradle.kts": _gradle,
    "go.mod": _go_mod,
    "Gemfile": _ruby,
    ".gemspec": _ruby,
    ".csproj": _csproj,
}


def published_and_required(files: dict[str, str]) -> tuple[set[str], set[str]]:
    """The names the manifests publish and those they depend on, without the space's own."""
    published: set[str] = set()
    required: set[str] = set()
    for path, text in files.items():
        relative = PurePosixPath(path)
        reader = _READERS.get(relative.name) or _READERS.get(relative.suffix)
        if reader is None:
            continue
        try:
            found = list(reader(relative, text))
        except Exception as e:
            logger.debug("manifest not read: %s (%s)", path, type(e).__name__)
            continue
        for is_published, name in found:
            (published if is_published else required).add(name)
    return published, required - published
