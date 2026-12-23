# Languages

CodeKB parses supported languages into components:

| Language | Additional notes |
|---|---|
| C | |
| C++ | |
| C# | |
| COBOL | `.cbl`, `.cob`, `.cobol`, `.cpy`; fixed format only; see [COBOL notes](#cobol) |
| CloudFormation | YAML or JSON templates, SAM included; see [CloudFormation notes](#cloudformation) |
| Dart | See [Dart notes](#dart) |
| Go | |
| Groovy | `.groovy`, `.gradle`; see [Groovy notes](#groovy) |
| Java | |
| JavaScript | |
| JCL | `.jcl`, `.proc`, `.prc`; see [JCL notes](#jcl) |
| Kotlin | |
| Markdown | design documents and ADRs only; see [Documents and API specifications](configuration.md#documents-and-api-specifications) |
| OpenAPI | OpenAPI 3 and Swagger 2, YAML or JSON |
| Objective-C | `.m`; `.mm` is not supported and `.h` headers are read as C or C++ |
| PHP | |
| Python | |
| Ruby | |
| Rust | |
| SQL | `.sql`; see [SQL notes](#sql) |
| Scala | `.scala`, `.sc`; Scala 2 and 3 |
| Swift | `.swift` |
| Terraform | HCL files |
| TypeScript | |
| Vue | `.vue`; the `<script>` and `<script setup>` blocks |

Files in other languages are skipped, and the space shows how many. Tests, build
output and AI-agent folders are excluded by default; see
[How do exclusion patterns work?](faq.md#how-do-exclusion-patterns-work).

## Mainframe members

These extensions are recognised. A language without a parser is counted as
skipped, and the space shows how many:

| Language | Extensions |
|---|---|
| cobol | `.cbl`, `.cob`, `.cobol`, `.cpy` |
| jcl | `.jcl`, `.proc`, `.prc` |
| rpg | `.rpg`, `.rpgle`, `.sqlrpgle` |
| pl-i | `.pli`, `.pl1` |
| hlasm | `.hlasm`, `.mlc` |
| assembler | `.asm` |
| rexx | `.rexx`, `.rex` |
| bms | `.bms` |
| natural | `.nsp`, `.nsn`, `.nss`, `.nsh`, `.nsl`, `.nsg`, `.nsa`, `.nsc`, `.nsm` |

`.asm` is counted as `assembler`; a path pattern can map a folder to `hlasm`.
Members without an extension are recognised only through
[language path patterns](configuration.md#language-path-patterns). RPG, PL/I,
HLASM, assembler, REXX, BMS and Natural are counted only.

## Dart

Know these limits before relying on a Dart space, especially its call edges:

- **Classes with declaring constructors are missing.** The Dart grammar CodeKB
  uses (`tree-sitter-dart` 0.1.0) predates Dart 3.13's declaring constructors, so a
  class written as `class Foo() extends Bar {}` is not indexed. Its methods may
  appear as top-level functions instead. Enums with declaring constructors are
  parsed correctly.
- **Generated files are skipped:** `*.g.dart`, `*.freezed.dart`, `*.gr.dart` and
  `*.mocks.dart`.
- **Generic named-constructor calls aren't followed.** A call such as
  `Box<int>.named()` gets no call edge, even when the constructor declaration is
  indexed.
- **Calls through static factory results can resolve to the wrong class.** Type
  inference assumes a class-like factory returns its own class, so a later call
  through that value can target the factory's class when the factory actually
  returns another type.

Classes, mixins, extensions, extension types and typedefs are all stored as
`class` components; the signature shows which one it is.

## Groovy

A script with top-level statements, every `.gradle` file included, has one
`<script>` component that holds those calls. The Groovy grammar has limits: an
untyped parameter is reported as a parse error (its name is kept), and inside a
method a command without parentheses followed by a string (`println "done"`) is
not seen as a call.

## COBOL

Programs, sections and paragraphs become components, and `PERFORM`, `THRU`
included, becomes a call edge within its program. A `cobol` file without an
`IDENTIFICATION DIVISION` is a copybook: it becomes a component with its
records, fields and condition names, or, when it holds procedure code or does not
parse, the copybook component alone. Know these limits:

- Source must be fixed format (sequence area in columns 1 to 6). A free-format
  file is reported as a parse error and yields no components.
- `COPY`, with or without `REPLACING`, links to the copybook of that name; with
  `OF` or `IN` the copybook in the folder of that name is preferred. The copied
  text is not expanded into the program. A name no copybook answers to, or that
  several do, is recorded on the knowledge base and counted in the space
  statistics, and gets no edge.
- `CALL` with a literal name becomes a call edge when exactly one program in the
  space answers to the name, by `PROGRAM-ID` or member name. A `CALL` through a
  variable, and a name that no program or several programs answer to, get no edge.
- A qualified name (`PERFORM A OF B`) resolves by `A` alone, to the first
  paragraph of that name in the program.
- Sources are read as UTF-8; EBCDIC is not supported.
- The grammar library is fetched when the image is built, not by the running
  service. Without it COBOL files are reported as skipped; see
  [How the image is built](development.md#how-the-image-is-built).

The grammar is [tree-sitter-cobol](https://github.com/nolanlwin/tree-sitter-cobol)
(MIT), from tree-sitter-language-pack 2.0.0 (MIT).

## JCL

Jobs, steps, in-stream and cataloged procedures, include members and DD
statements become components. Know these limits:

- A step's `PGM=` or `PROC`, and an `INCLUDE MEMBER=`, link to the program,
  procedure or member of that name in the space. In-stream procedures are looked
  at first. A name that nothing or several members answer to is shown with the
  component's dependencies and counted in the space statistics, and gets no edge.
  Utility programs outside the space (`IEBGENER`) are counted this way too.
- In-stream data is skipped and never stored; dataset contents are never read.
- A symbolic parameter is substituted only when the same member gives it exactly
  one literal value with `SET` or a `PROC` default.
- A backward reference (`PGM=*.STEP.DD`) is recorded as unresolved.
- `IF`/`THEN`/`ELSE` conditions are not evaluated.
- Sources are read as UTF-8; EBCDIC is not supported.

## CloudFormation

A `.yaml`, `.yml`, `.json` or `.template` file is a template when it has a
top-level `AWSTemplateFormatVersion` key, or a top-level `Resources` entry whose
`Type` starts with `AWS::`, within its first 256 KiB. Other files with those
extensions are neither analysed nor counted as skipped. Resources, outputs and
parameters become components; `Ref`, `Fn::GetAtt`, `Fn::Sub` and `DependsOn`
inside a template become call edges. No AWS service is called.

## SQL

Tables, views, functions, procedures and triggers become components, and the
objects that views, routines and triggers read or write become call edges.
References in a statement outside a definition are not recorded. The grammar
covers procedural dialects (PL/pgSQL, T-SQL control flow) only in part: such a
body can be reported as a parse error, keeping the routine and the references
that were recognised.
