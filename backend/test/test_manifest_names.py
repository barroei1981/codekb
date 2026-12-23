"""The packages a repository publishes and requires, read from its manifests."""

import pytest

from src.service.manifest_names import is_manifest, published_and_required


@pytest.mark.parametrize(
    "path, text, published, required",
    [
        (
            "package.json",
            '{"name": "@a/ui", "dependencies": {"react": "1"}, "devDependencies": {"x": "1"}}',
            {"npm:@a/ui"},
            {"npm:react", "npm:x"},
        ),
        (
            "pyproject.toml",
            '[project]\nname = "My_Lib"\ndependencies = ["requests>=2", "boto3[crt]"]\n',
            {"pypi:my-lib"},
            {"pypi:requests", "pypi:boto3"},
        ),
        (
            "setup.cfg",
            "[metadata]\nname = old.lib\n[options]\ninstall_requires =\n    six>=1\n",
            {"pypi:old-lib"},
            {"pypi:six"},
        ),
        (
            "pom.xml",
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><groupId>g</groupId>'
            "<artifactId>a</artifactId><dependencies><dependency><groupId>h</groupId>"
            "<artifactId>b</artifactId></dependency></dependencies></project>",
            {"maven:g:a"},
            {"maven:h:b"},
        ),
        (
            "lib/build.gradle.kts",
            'group = "g"\ndependencies { implementation("h:b:1.0") }\n',
            {"maven:g:lib"},
            {"maven:h:b"},
        ),
        (
            "go.mod",
            "module example.com/a\n\nrequire (\n\texample.com/b v1.0.0\n)\n"
            "require example.com/c v2\n",
            {"go:example.com/a"},
            {"go:example.com/b", "go:example.com/c"},
        ),
        ("Gemfile", "gem 'rails', '~> 7'\n", set(), {"gem:rails"}),
        (
            "a.gemspec",
            'Gem::Specification.new do |s|\n  s.name = "a"\n  s.add_dependency "b"\nend\n',
            {"gem:a"},
            {"gem:b"},
        ),
        (
            "src/Orders.csproj",
            '<Project><ItemGroup><PackageReference Include="Serilog" /></ItemGroup></Project>',
            {"nuget:orders"},
            {"nuget:serilog"},
        ),
    ],
)
def test_each_manifest_format(path, text, published, required):
    assert is_manifest(path)
    assert published_and_required({path: text}) == (published, required)


@pytest.mark.parametrize(
    "path, text",
    [
        ("package.json", "not json"),
        ("pom.xml", '<!DOCTYPE p [<!ENTITY a "x">]><project><artifactId>&a;</artifactId></project>'),
        ("pyproject.toml", "[project\n"),
    ],
)
def test_an_unreadable_manifest_names_nothing(path, text):
    assert published_and_required({path: text}) == (set(), set())
