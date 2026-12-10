"""CORE structural validators: the rules RFC-8 v2 states for every node.

Each check reads the focus node, at most its parent / children, and the
index lookups its own references need, so one node costs O(neighbourhood):

- `id_is_valid`: the node id and every declaration it carries match
  `ID_PATTERN` (upstream "IDs"; UUIDs are allowed, not required).
- `ids_unique_in_document`: no id is used twice among the nodes and
  declarations of one document (upstream "`Declaration` interface").
- `known_types`: node and trait types are keywords the revision names or URIs.
- `node_fields_allowed`: a collection has no node fields and carries `nodes`
  or `path`; a multiscale has only `coordinateSystems`,
  `coordinateTransformations` and `data`. No `attributes` bag survives.
- `multiscale_is_complete`: a multiscale carries `coordinateSystems`,
  `coordinateTransformations` and `data`, with at least one coordinate system
  and one array, each well-formed; every array but the first carries
  `downsamplingTransformations`.
- `multiscale_transformations_wellformed`: a multiscale's
  `coordinateTransformations` go from the multiscale itself (its array space)
  to one coordinate system it declares.
- `references_resolve`: a same-document reference (a `{type, ref}` object, or a
  bare id in a transformation's `input` / `output`) points at a declaration of
  its type (upstream "`Reference` interface"). References carrying a `path`
  are not resolved here.
- `extension_types_declared`: every URI type (node, trait or path type) is
  covered by the document's `extensionManifest` (upstream "Extension manifest").
- `manifest_well_formed`: at each document root, the manifest parses, its ids
  are unique and every entry lists at least one `jsonschema` / `linkml` schema
  (upstream "Extension manifest" section).
- `must_understand_supported`: a URI type from a `mustUnderstand` extension is
  only acceptable when this process registered the extension (upstream "The
  `mustUnderstand` flag").
- `external_unresolved`: in a fully resolved view, no node is left external.
- `paths_are_core` (opt-in): every path object uses the `relative` format, the
  only core one (upstream "`Path` interface"), and a built-in path type. Not bundled: this package
  resolves all formats and accepts URI path types.

All but `multiscale_is_complete` (which validates through the pydantic
`MultiscaleFields` model) run without pydantic.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Iterator, Mapping

from ngio_collections._optional import require_pydantic
from ngio_collections._types import JSONValue
from ngio_collections.graph import find_declaration, iter_declarations, local_ids
from ngio_collections.models._ids import ID_PATTERN, is_id
from ngio_collections.models._manifest import (
    SCHEMA_TYPES,
    ExtensionManifestEntry,
    is_extension_type,
)
from ngio_collections.models._multiscale_keys import (
    COORDINATE_SYSTEMS_KEY,
    COORDINATE_TRANSFORMATIONS_KEY,
    MULTISCALE_FIELDS,
)
from ngio_collections.models._paths import BUILTIN_PATH_TYPES
from ngio_collections.models._vocabulary import BUILTIN_TRAIT_TYPES
from ngio_collections.resolve import document_records, is_path_object
from ngio_collections.validate._engine import ValidationError

if TYPE_CHECKING:
    from ngio_collections.api._node import Node

NODE_TYPES = frozenset({"collection", "multiscale"})
"""Keyword node types RFC-8 v2 defines."""


def id_is_valid(node: Node) -> None:
    """The node id and every declaration it carries must match `ID_PATTERN`."""
    if not is_id(node.id):
        raise ValidationError(
            f"node id {node.id!r} is not a valid id (pattern {ID_PATTERN})"
        )
    for declaration in iter_declarations(node.record):
        if not is_id(declaration["id"]):
            raise ValidationError(
                f"{declaration['type']} id {declaration['id']!r} is not a valid id "
                f"(pattern {ID_PATTERN})"
            )


def _document_ids(node: Node) -> Iterator[str]:
    """Yield every id the document opened by `node` declares, repeats included.

    A resolved boundary node belongs to two documents. The one that declares
    it holds its entry: the entry's id and whatever the entry's own traits and
    fields declare. The one it points at holds the target root: the id that
    document gives it and the declarations of the target itself.
    """
    tree = node.tree
    for key in document_records(tree, node.node_id):
        record = tree.record(key)
        edge = record.edge
        if edge is None:
            yield record.id
        elif key == node.node_id:  # the target side of the boundary
            yield local_ids(record)[-1]
            own = {k: v for k, v in record.traits.items() if k not in edge.traits}
            record = replace(record, traits=own, edge=None)
        else:  # the entry side
            yield record.id
            record = replace(record, traits=edge.traits, fields=edge.fields, edge=None)
        for declaration in iter_declarations(record):
            yield str(declaration["id"])


def ids_unique_in_document(node: Node) -> None:
    """No id is used twice in one document, nodes and declarations alike.

    Runs on the node that opens a document (the tree root, or a node whose
    document differs from its parent's) and looks at that document only: the
    same id may appear again in another document.
    """
    parent = node.parent()
    if parent is not None and parent.document_url == node.document_url:
        return
    seen: set[str] = set()
    repeated: set[str] = set()
    for declared in _document_ids(node):
        (repeated if declared in seen else seen).add(declared)
    if repeated:
        raise ValidationError(
            f"ids used more than once in this document: {sorted(repeated)}"
        )


def known_types(node: Node) -> None:
    """Node and trait types must be revision keywords or extension URIs."""
    if node.type not in NODE_TYPES and not is_extension_type(node.type):
        raise ValidationError(
            f"unknown node type {node.type!r}: built-in types are "
            f"{sorted(NODE_TYPES)}; extension types are URIs"
        )
    for trait_type in node.traits:
        if trait_type not in BUILTIN_TRAIT_TYPES and not is_extension_type(trait_type):
            raise ValidationError(
                f"unknown trait type {trait_type!r}: built-in traits are "
                f"{sorted(BUILTIN_TRAIT_TYPES)}; extension traits are URIs"
            )


def node_fields_allowed(node: Node) -> None:
    """Built-in node types carry only the fields the revision gives them."""
    if "attributes" in node.fields:
        raise ValidationError(
            "node carries an `attributes` bag; RFC-8 v2 replaced it with typed `traits`"
        )
    if node.type == "collection" and node.fields:
        raise ValidationError(
            f"collection carries unexpected fields {sorted(node.fields)}; "
            "a collection has only `nodes`, `path` and `traits`"
        )
    if (
        node.type == "collection"
        and node.record.children is None
        and node.record.path is None
        and node.record.edge is None
    ):
        raise ValidationError("collection carries neither `nodes` nor `path`")
    if node.type == "multiscale":
        extra = set(node.fields) - MULTISCALE_FIELDS
        if extra:
            raise ValidationError(
                f"multiscale carries unexpected fields {sorted(extra)}; "
                f"allowed: {sorted(MULTISCALE_FIELDS)}"
            )


def multiscale_is_complete(node: Node) -> None:
    """A multiscale body declares well-formed coordinate systems and arrays.

    `coordinateTransformations` is required. Every array but the first must
    carry `downsamplingTransformations`.
    Validates the fields through `MultiscaleFields`, so it needs pydantic.
    """
    if node.type != "multiscale" or node.is_external:
        return
    require_pydantic("multiscale_is_complete")
    from ngio_collections.models._multiscale import MultiscaleFields

    try:
        fields = MultiscaleFields.model_validate(dict(node.fields))
    except Exception as exc:  # pydantic.ValidationError
        raise ValidationError(f"multiscale fields do not validate: {exc}") from exc
    if not fields.coordinate_systems:
        raise ValidationError("multiscale declares no coordinate system")
    if not fields.arrays:
        raise ValidationError("multiscale declares no array")


def _local_ref(value: object, kind: str) -> str | None:
    """Return the id a same-document reference of type `kind` names, else `None`.

    A bare string is such a reference when the field holding it determines the
    type (the caller's `kind`); the object form is `{type: kind, ref}` without
    a `path`.
    """
    if isinstance(value, str):
        return value
    if not isinstance(value, Mapping) or value.get("type") != kind:
        return None
    ref = value.get("ref")
    return ref if isinstance(ref, str) and value.get("path") is None else None


def multiscale_transformations_wellformed(node: Node) -> None:
    """A multiscale's transformations map its array space into one of its systems.

    Array objects have no id, so every `input` must be a same-document
    reference to the multiscale itself, standing for the array space of its
    highest-resolution array. In a resolved view the id is the one the
    multiscale's own document gives it, which may differ from the id of its
    entry in the collection. Every `output` must be a same-document
    `coordinate_system` reference to a system the multiscale declares, and all
    outputs must name the same one. Both are read as a bare id string (the
    form the text recommends) or as a typed `{type, ref}` object.
    """
    if node.type != "multiscale" or node.is_external:
        return
    transforms = node.fields.get(COORDINATE_TRANSFORMATIONS_KEY)
    systems = node.fields.get(COORDINATE_SYSTEMS_KEY)
    if not isinstance(transforms, list) or not isinstance(systems, list):
        return  # missing or malformed fields are `multiscale_is_complete`'s concern
    system_ids = {s.get("id") for s in systems if isinstance(s, Mapping)}
    own_id = local_ids(node.record)[-1]  # the id used inside its own document
    outputs: set[str] = set()
    for transform in transforms:
        if not isinstance(transform, Mapping):
            return
        source, target = transform.get("input"), transform.get("output")
        if _local_ref(source, "multiscale") != own_id:
            raise ValidationError(
                "multiscale transformation input must reference the multiscale "
                f"itself ({own_id!r}), got {source!r}"
            )
        target_id = _local_ref(target, "coordinate_system")
        if target_id is None or target_id not in system_ids:
            raise ValidationError(
                "multiscale transformation output must reference a coordinate "
                f"system this multiscale declares, got {target!r}"
            )
        outputs.add(target_id)
    if len(outputs) > 1:
        raise ValidationError(
            "multiscale transformations must all output to the same coordinate "
            f"system, got {sorted(outputs)}"
        )


def _walk_references(value: object) -> Iterator[Mapping[str, JSONValue]]:
    """Yield every `{type, ref}` reference object nested in `value`."""
    if isinstance(value, Mapping):
        if isinstance(value.get("ref"), str) and isinstance(value.get("type"), str):
            yield value
        for item in value.values():
            yield from _walk_references(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_references(item)


def _transformation_ends(node: Node) -> Iterator[tuple[object, str]]:
    """Yield each `input` / `output` value with the type its field determines.

    In a multiscale's `coordinateTransformations` the `input` is a `multiscale`
    reference and the `output` a `coordinate_system` one; in a `scene` trait
    both are `coordinate_system` references.
    """
    sources: list[tuple[object, str]] = []
    if node.type == "multiscale":
        sources.append(
            (node.record.fields.get(COORDINATE_TRANSFORMATIONS_KEY), "multiscale")
        )
    scene = node.record.traits.get("scene")
    if isinstance(scene, Mapping):
        sources.append((scene.get(COORDINATE_TRANSFORMATIONS_KEY), "coordinate_system"))
    for transforms, input_kind in sources:
        if not isinstance(transforms, list):
            continue
        for transform in transforms:
            if isinstance(transform, Mapping):
                yield transform.get("input"), input_kind
                yield transform.get("output"), "coordinate_system"


def _same_document_refs(node: Node) -> Iterator[tuple[str, str]]:
    """Yield `(id, type)` for the node's references into its own document.

    Those are the `{type, ref}` objects that carry no `path`, and the bare-string
    `input` / `output` of its transformations, typed by the field holding them.
    """
    for container in (node.record.fields, node.record.traits):
        for ref in _walk_references(dict(container)):
            if ref.get("path") is None:
                yield str(ref["ref"]), str(ref["type"])
    for value, kind in _transformation_ends(node):
        if isinstance(value, str):
            yield value, kind


def references_resolve(node: Node) -> None:
    """Every same-document reference names a declaration of its type.

    A reference is a `{type, ref}` object or, in the `input` / `output` of a
    transformation, a bare id string whose type the field determines. Node
    references are looked up in the id index, other declarations (coordinate
    systems, acquisitions) in the declaration index of the tree the node
    belongs to. References carrying a `path` locate another document and are
    not resolved here; the type the field requires is still checked.
    """
    tree = node.tree
    for value, kind in _transformation_ends(node):
        if isinstance(value, Mapping) and value.get("type") != kind:
            raise ValidationError(
                f"transformation reference must be of type {kind!r}, got {value!r}"
            )
    for target, kind in _same_document_refs(node):
        if any(tree.record(k).type == kind for k in tree.find(target)):
            continue
        found = False
        for key in tree.declarations(target):
            declaration = find_declaration(tree.record(key), target)
            if declaration is not None and declaration.get("type") == kind:
                found = True
                break
        if not found:
            raise ValidationError(
                f"reference {target!r} of type {kind!r} does not resolve to a "
                f"{kind} declared in this document"
            )


def _manifest_entries(node: Node, url: str | None) -> list[ExtensionManifestEntry]:
    """Return the parsed manifest of the document at `url` in the node's tree.

    Malformed entries are skipped here; `manifest_well_formed` reports them.
    """
    if url is None:
        return []
    entries: list[ExtensionManifestEntry] = []
    for raw in node.tree.manifests.get(url, ()):
        try:
            entries.append(ExtensionManifestEntry.from_dict(raw))
        except ValueError:
            continue
    return entries


def _entry_types(node: Node) -> tuple[str, ...]:
    """The types a node's declaring entry carries besides traits: its type and path type."""
    path = node.record.path
    if path is not None and is_extension_type(path.type):
        return (node.type, path.type)
    return (node.type,)


def _require_declared(
    type_name: str, entries: list[ExtensionManifestEntry], where: str
) -> None:
    """Raise unless `type_name` is a keyword or is covered by `entries`."""
    if not is_extension_type(type_name):
        return
    if not any(entry.covers(type_name) for entry in entries):
        raise ValidationError(
            f"extension type {type_name!r} is not declared in the "
            f"`extensionManifest` of {where!r}"
        )


def extension_types_declared(node: Node) -> None:
    """Every URI node / trait / path type is declared by the document that uses it.

    A resolved boundary node spans two documents: the traits and path type of
    its declaring entry are checked against the declaring document's manifest,
    the target's own traits against the target document's, and the node type
    against both.
    """
    if node.is_detached:
        return
    own_url = node.document_url
    own_entries = _manifest_entries(node, own_url)
    edge = node.record.edge
    if edge is None:
        for type_name in (*_entry_types(node), *node.traits):
            _require_declared(type_name, own_entries, str(own_url))
        return
    entry_entries = _manifest_entries(node, edge.origin_url)
    for type_name in _entry_types(node):
        _require_declared(type_name, entry_entries, str(edge.origin_url))
    _require_declared(node.type, own_entries, str(own_url))
    for trait_type in edge.traits:
        _require_declared(trait_type, entry_entries, str(edge.origin_url))
    for trait_type in node.traits:
        if trait_type not in edge.traits:
            _require_declared(trait_type, own_entries, str(own_url))


def manifest_well_formed(node: Node) -> None:
    """At a document root, the `extensionManifest` meets the spec's MUSTs.

    Runs on the node that opens a document (the tree root, or a node whose
    document differs from its parent's). Every entry must parse, extension ids
    must be unique within the manifest, and every entry must list at least one
    schema of a known kind (`jsonschema` or `linkml`).
    """
    url = node.document_url
    if url is None:
        return
    parent = node.parent()
    if parent is not None and parent.document_url == url:
        return
    seen: set[str] = set()
    for raw in node.tree.manifests.get(url, ()):
        try:
            entry = ExtensionManifestEntry.from_dict(raw)
        except ValueError as exc:
            raise ValidationError(
                f"malformed `extensionManifest` entry: {exc}"
            ) from exc
        if entry.id in seen:
            raise ValidationError(
                f"extension {entry.id!r} is declared twice in the "
                f"`extensionManifest` of {url!r}"
            )
        seen.add(entry.id)
        if not entry.schemas:
            raise ValidationError(
                f"extension {entry.id!r} lists no schema; the manifest entry "
                "needs at least one"
            )
        for schema in entry.schemas:
            if schema.type not in SCHEMA_TYPES:
                raise ValidationError(
                    f"extension {entry.id!r} lists a schema of unknown kind "
                    f"{schema.type!r}; known kinds are {sorted(SCHEMA_TYPES)}"
                )


def _require_understood(
    type_name: str, entries: list[ExtensionManifestEntry], registered: set[str]
) -> None:
    """Raise if `type_name` belongs to a `mustUnderstand` extension not in `registered`."""
    if not is_extension_type(type_name):
        return
    for entry in entries:
        if (
            entry.must_understand
            and entry.covers(type_name)
            and (entry.id not in registered)
        ):
            raise ValidationError(
                f"extension type {type_name!r} belongs to {entry.id!r}, which is "
                "flagged `mustUnderstand` but is not registered in this process "
                "(`register_extension`)"
            )


def must_understand_supported(node: Node) -> None:
    """URI types of `mustUnderstand` extensions are understood by this process.

    "Understood" means the extension is registered in the default registry
    (`EXTENSIONS`, via `register_extension`). The declaring-entry / target split
    follows `extension_types_declared`.
    """
    if node.is_detached:
        return
    from ngio_collections.api._extensions import EXTENSIONS

    registered = {entry.id for entry in EXTENSIONS}
    own_entries = _manifest_entries(node, node.document_url)
    edge = node.record.edge
    if edge is None:
        for type_name in (*_entry_types(node), *node.traits):
            _require_understood(type_name, own_entries, registered)
        return
    entry_entries = _manifest_entries(node, edge.origin_url)
    for type_name in _entry_types(node):
        _require_understood(type_name, entry_entries, registered)
    _require_understood(node.type, own_entries, registered)
    for trait_type in edge.traits:
        _require_understood(trait_type, entry_entries, registered)
    for trait_type in node.traits:
        if trait_type not in edge.traits:
            _require_understood(trait_type, own_entries, registered)


def external_unresolved(node: Node) -> None:
    """In a resolved view, a node still external could not be resolved.

    A node whose path is URI-typed locates data and is never resolved; it is
    not reported.
    """
    if node.tree.mode != "resolved" or node.parent() is None:
        return
    path = node.record.path
    if node.is_external and (path is None or path.is_document):
        raise ValidationError(
            f"external node {node.id!r} ({node.ref_path!r}) could not be resolved: "
            "missing document, type or id mismatch, cycle, or unsupported path format"
        )


def _walk_path_objects(value: object) -> Iterator[Mapping[str, JSONValue]]:
    """Yield every path object nested in `value`."""
    if isinstance(value, Mapping):
        if is_path_object(value):
            yield value
            return
        for item in value.values():
            yield from _walk_path_objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_path_objects(item)


def paths_are_core(node: Node) -> None:
    """Opt-in: every path object on the node uses the core `relative` format and a built-in type."""
    path = node.record.path
    if path is not None:
        _require_core_path(path.type, path.format, path.href, "node path")
    for container in (node.record.fields, node.record.traits):
        for obj in _walk_path_objects(dict(container)):
            _require_core_path(
                str(obj.get("type")),
                str(obj.get("format")),
                str(obj.get("href")),
                "path object",
            )


def _require_core_path(type_: str, format_: str | None, href: str, what: str) -> None:
    """Raise unless the path uses a built-in type and the `relative` format."""
    if type_ not in BUILTIN_PATH_TYPES:
        raise ValidationError(f"{what} uses non-core type {type_!r} (href {href!r})")
    if format_ != "relative":
        raise ValidationError(
            f"{what} uses non-core format {format_!r} (href {href!r})"
        )


CORE_VALIDATORS = (
    id_is_valid,
    ids_unique_in_document,
    known_types,
    node_fields_allowed,
    multiscale_is_complete,
    multiscale_transformations_wellformed,
    references_resolve,
    extension_types_declared,
    manifest_well_formed,
    must_understand_supported,
    external_unresolved,
)
"""The structural checks every revision-2 document must pass."""
