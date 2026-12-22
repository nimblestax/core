"""Project rules. `nsx validate` runs these with no workspace."""

from nimblestax import names, sql
from nimblestax.diagnostics import Diagnostic, error
from nimblestax.kinds import model as model_kind
from nimblestax.kinds import seed as seed_kind
from nimblestax.kinds import source as source_kind
from nimblestax.kinds.model import Model, References
from nimblestax.kinds.platform import SHARED_DOMAIN, Platform
from nimblestax.kinds.seed import Seed
from nimblestax.load.project import Project
from nimblestax.names import Table


def check(project: Project) -> list[Diagnostic]:
    known = _tables(project)
    views = _materialized_views(project)
    diagnostics = []
    reads: dict[Table, set[Table]] = {}
    for model in project.models:
        file = model.sql_file.relative_to(project.root).as_posix()
        try:
            query = sql.parse(model.query)
        except sql.Unparseable as failure:
            diagnostics.append(_unparseable(file, failure))
            continue
        found = _resolved(project, query.reads)
        streams = _resolved(project, query.streams)
        # A loop across Domains needs a read of another Domain's gold, which is its own failure.
        reads[_gold(project, model)] = {
            read for read in found if read.system_or_domain == model.domain.lower()
        }
        diagnostics += _reads(project, known, file, query)
        diagnostics += _build_order(project, known, model, file, found, streams)
        diagnostics += [
            _stream_of_materialized_view(file, streams[read])
            for read in sorted(streams.keys() & views, key=str)
        ]
        diagnostics += [_unqualified(project, file, name) for name in query.unqualified]
        diagnostics += [_computed(project, file, computed) for computed in query.computed]
        diagnostics += [_file_read(file, found) for found in query.file_reads]
        diagnostics += [_raw_placeholder(file, found) for found in query.raw_placeholders]
    return (
        diagnostics
        + _referenced_tables(project, known)
        + _cycles(project, reads)
        + _seeds_named_like_gold_models(project)
        + _named_like_a_quarantine(project)
    )


def _resolved(project: Project, written: dict[sql.Written, sql.Found]) -> dict[Table, sql.Found]:
    """Each name written in the project's Naming Style, by the table it names."""
    found = {}
    for name, where in written.items():
        table = names.table_named(project.platform, name)
        if table:
            found.setdefault(table, where)
    return found


def _reads(project: Project, known: set[Table], file: str, query: sql.Query):
    """Every read must be a table in the project, by its Logical Name. A real table name, or a
    Logical Name in another Naming Style's shape, gets the Logical Name to write."""
    diagnostics = []
    for read, written in sorted(query.reads.items()):
        if names.table_named(project.platform, read) in known:
            continue
        real = names.table_for_real_name(project, read)
        if real in known:
            diagnostics.append(_real_name(project, file, written, real))
        elif real:
            diagnostics.append(_real_name_of_no_table(project, file, written, real))
        elif not names.table_named(project.platform, read) and (
            split := names.without_environment(project.platform, read)
        ):
            diagnostics.append(_real_name_of_unknown_parts(project, known, file, written, split))
        elif in_other_style := _in_other_style(project, known, read):
            diagnostics.append(_other_styles_shape(project, file, written, *in_other_style))
        elif len(read) != names.logical_name_parts(project.platform.naming.style):
            diagnostics.append(_unqualified(project, file, written))
        else:
            diagnostics.append(_unresolved(project, known, file, read, written))
    return diagnostics


def _in_other_style(
    project: Project, known: set[Table], read: sql.Written
) -> tuple[str, Table] | None:
    """The other Naming Style, and the table in the project, a name would be written for."""
    for style in names.other_styles(project.platform):
        table = names.table_named(project.platform, read, style)
        if table in known:
            return style, table
    return None


def _build_order(
    project: Project,
    known: set[Table],
    model: Model,
    file: str,
    reads: dict[Table, sql.Found],
    streams: dict[Table, sql.Found],
) -> list[Diagnostic]:
    """A Gold Model reads silver and gold, never bronze. It reads any Source System's silver and
    its own Domain's gold, and from other Domains only the Shared Domain's gold.

    So every read points to a step built earlier, and Domains can't read each other in a loop.
    """
    bronze, silver = (layer.lower() for layer in project.platform.source_layers)
    domain = model.domain.lower()
    shared = _shared_gold(project, known, domain)
    upserts = {
        Table(source.system, silver, source.name)
        for source in project.sources
        if source.silver.keys
    }
    diagnostics = []
    for read, written in sorted(reads.items(), key=lambda item: str(item[0])):
        if read not in known:
            continue  # Reported as a table that isn't in the project.
        if read.layer == bronze:
            silver_of = Table(read.system_or_domain, silver, read.entity)
            diagnostics.append(_bronze_read(file, written, _logical(project, silver_of)))
        elif read.layer != silver and read.system_or_domain != domain and read not in shared:
            diagnostics.append(_other_domains_gold(file, written, read))
        elif read in streams and read in upserts:
            diagnostics.append(_stream_of_upsert(file, streams[read]))
    return diagnostics


def _shared_gold(project: Project, known: set[Table], domain: str) -> set[Table]:
    """The Shared Domain's gold, which a Gold Model in any other Domain may read."""
    if domain == SHARED_DOMAIN:
        return set()
    model_layers = {layer.lower() for layer in project.platform.model_layers}
    return {
        name
        for name in known
        if name.system_or_domain == SHARED_DOMAIN and name.layer in model_layers
    }


def _materialized_views(project: Project) -> set[Table]:
    """Every table no stream may read: each Seed, and each Gold Model that reads no stream.

    A Gold Model whose SQL can't be read is left out, because it's reported on its own.
    """
    views = {_seeded(project, seed) for seed in project.seeds}
    for model in project.models:
        try:
            streaming = sql.streams(model.query)
        except sql.Unparseable:
            continue
        if not streaming:
            views.add(_gold(project, model))
    return views


def _stream_of_materialized_view(file: str, written: sql.Found) -> Diagnostic:
    return error(
        "NSX212",
        file,
        f"{written.text} is a materialized view, which Databricks can recompute in full, and"
        " `STREAM(...)` reads only new rows. The pipeline would fail when it starts.",
        f"Read it without `STREAM(...)`, as `FROM {written.text}`, so this Gold Model refreshes"
        " from the whole table.",
        written.line,
    )


def _stream_of_upsert(file: str, written: sql.Found) -> Diagnostic:
    return error(
        "NSX211",
        file,
        f"{written.text} is upsert silver, which changes rows in place, and `STREAM(...)` reads"
        " only new rows. The pipeline would fail at runtime, after its first update.",
        f"Read it without `STREAM(...)`, as `FROM {written.text}`, so this Gold Model refreshes"
        " from the whole table.",
        written.line,
    )


def _bronze_read(file: str, written: sql.Found, silver: str) -> Diagnostic:
    return error(
        "NSX210",
        file,
        f"{written.text} is bronze, which only its silver reads. Bronze keeps rows as they"
        " landed, so a Gold Model reads silver, built after it.",
        f"Read {silver} instead.",
        written.line,
    )


def _other_domains_gold(file: str, written: sql.Found, read: Table) -> Diagnostic:
    return error(
        "NSX209",
        file,
        f"{written.text} is the {read.system_or_domain} Domain's gold. Nobody reads another"
        " Domain's gold, so each Domain can change its own.",
        "Build it from a Source System's silver, or move what's shared into the Shared Domain.",
        written.line,
    )


def _referenced_tables(project: Project, known: set[Table]) -> list[Diagnostic]:
    """A `references` Test reads its other table on the same preview, so the project builds it."""
    diagnostics = []
    for model in project.models:
        for test in model.tests:
            if not isinstance(test, References):
                continue
            to = tuple(test.references.to.split("."))
            if names.table_named(project.platform, to) in known:
                continue
            file = model.config_file.relative_to(project.root).as_posix()
            ours = project.platform.naming.style
            refers = f"`{test.name}` refers to `{test.references.to}`"
            if in_other_style := _in_other_style(project, known, to):
                style, table = in_other_style
                message = (
                    f"{refers}, a Logical Name under `{style}`, and this project's Naming Style"
                    f" is `{ours}`."
                )
                fix = (
                    f"Write `to` as `{_logical(project, table)}`, its Logical Name under `{ours}`."
                )
            else:
                message = f"{refers}, which isn't a table in this project."
                fix = (
                    "Correct `to` to the Logical Name of a Source, Seed or Gold Model, such as"
                    f" `{_logical(project, Table(SHARED_DOMAIN, 'gold', 'dim_customers'))}`."
                )
            diagnostics.append(error("NSX213", file, message, fix))
    return diagnostics


def _gold(project: Project, model: Model) -> Table:
    return Table(model.domain, model.layer, model.name)


def _cycles(project: Project, reads: dict[Table, set[Table]]) -> list[Diagnostic]:
    """Each loop of Gold Models reading each other, found once by a depth-first walk."""
    files = {
        _gold(project, model): model.sql_file.relative_to(project.root).as_posix()
        for model in project.models
    }
    finished: set[Table] = set()
    diagnostics = []

    def dotted(table: Table) -> str:
        return _logical(project, table)

    def walk(model: Table, path: list[Table]) -> None:
        path.append(model)
        for read in sorted(reads[model] & reads.keys(), key=dotted):
            if read in path:
                cycle = path[path.index(read) :]
                first = cycle.index(min(cycle, key=dotted))
                diagnostics.append(_cycle(project, files, cycle[first:] + cycle[:first]))
            elif read not in finished:
                walk(read, path)
        path.pop()
        finished.add(model)

    for model in sorted(reads, key=dotted):
        if model not in finished:
            walk(model, [])
    return sorted(diagnostics, key=lambda diagnostic: diagnostic.file)


def _cycle(project: Project, files: dict[Table, str], cycle: list[Table]) -> Diagnostic:
    loop = " → ".join(_logical(project, model) for model in [*cycle, cycle[0]])
    return error(
        "NSX208",
        files[cycle[0]],
        "A Gold Model can't read itself, directly or through other Gold Models,"
        f" because each must be built before it's read: {loop}.",
        "Remove one of these reads, so each Gold Model reads only tables built before it.",
    )


def _tables(project: Project) -> set[Table]:
    tables = set()
    for source in project.sources:
        for layer in project.platform.source_layers:
            tables.add(Table(source.system, layer, source.name))
        if source.silver.quarantining:
            silver = project.platform.source_layers[1]
            tables.add(Table(source.system, silver, source.quarantine))
    for seed in project.seeds:
        tables.add(_seeded(project, seed))
    for model in project.models:
        tables.add(_gold(project, model))
    return tables


def _seeded(project: Project, seed: Seed) -> Table:
    return Table(seed.domain, project.platform.seed_layer, seed.name)


def _seeds_named_like_gold_models(project: Project) -> list[Diagnostic]:
    """A Seed lands in its Domain's model Layer, beside the Gold Models there."""
    models = {_gold(project, model) for model in project.models}
    return [
        error(
            "NSX202",
            seed.config_file.relative_to(project.root).as_posix(),
            f"{_logical(project, _seeded(project, seed))} is both a Seed and a Gold Model.",
            "Rename the Seed or the Gold Model, so each has its own table.",
        )
        for seed in project.seeds
        if _seeded(project, seed) in models
    ]


def _named_like_a_quarantine(project: Project) -> list[Diagnostic]:
    """A Source's Quarantine table is in silver's schema, so no other Source may take its name."""
    silver = project.platform.source_layers[1]
    quarantines = {
        (source.system, source.quarantine): source.name
        for source in project.sources
        if source.silver.quarantining
    }
    return [
        error(
            "NSX202",
            source.config_file.relative_to(project.root).as_posix(),
            f"{_logical(project, Table(source.system, silver, source.name))} is also the"
            " Quarantine table"
            f" of the Source {quarantines[(source.system, source.name)]}.",
            "Rename this file, so each table has its own name.",
        )
        for source in project.sources
        if (source.system, source.name) in quarantines
    ]


def _unresolved(
    project: Project, known: set[Table], file: str, read: sql.Written, written: sql.Found
) -> Diagnostic:
    problems, fixes = _wrong_parts(project, known, read)
    return error("NSX201", file, " ".join(problems), " ".join(fixes), written.line)


def _real_name_of_unknown_parts(
    project: Project, known: set[Table], file: str, written: sql.Found, split: tuple[str, ...]
) -> Diagnostic:
    """A real table name with a part the project doesn't declare, such as an Environment it
    doesn't have: it's still a real name, so it gets its Logical Name and what's wrong in it."""
    env, *logical = split
    problems, fixes = _wrong_parts(project, known, tuple(logical))
    envs = list(project.platform.hosts)
    if env not in envs:
        problems.insert(
            0, f"`{env}` isn't an Environment in this project. Its {_listed('Environment', envs)}."
        )
    return error(
        "NSX205",
        file,
        " ".join([f"{written.text} is a real table name, which names one Environment.", *problems]),
        " ".join(
            [
                f"Use its Logical Name, {'.'.join(logical)}, so the same SQL works in every"
                " Environment.",
                *fixes,
            ]
        ),
        written.line,
    )


def _wrong_parts(
    project: Project, known: set[Table], read: sql.Written
) -> tuple[list[str], list[str]]:
    """What's wrong with a Logical Name, and how to fix each, read in the project's Naming Style:
    the same patterns that build Logical Names say which part is the Source System or Domain,
    and which the Layer.

    Each problem says what doesn't exist and what does, and never guesses what was meant.
    """
    platform = project.platform
    declared = {
        "{system_or_domain}": (
            "Source System or Domain",
            [name.lower() for name in (*platform.systems, *platform.domains)],
            "Correct it, or add it to `systems:` or `domains:` in the Platform Contract.",
        ),
        "{layer}": (
            "Layer",
            [layer.lower() for layer in (*platform.source_layers, *platform.model_layers)],
            "Correct the Layer, or add it to `naming.layers.models` in the Platform Contract.",
        ),
    }
    *prefix, _ = (part.lower() for part in read)
    if table := names.table_named(platform, read):
        if table in known:
            return [], []
        return (
            [f"`{'.'.join(prefix)}` has no table `{table.entity}`."],
            [f"Add {_makers(project, table)} called `{table.entity}`, or correct the name."],
        )
    patterns = names.logical_prefix_patterns(platform.naming.style)
    unknown = [
        (part, *declared[pattern])
        for pattern, part in zip(patterns, prefix, strict=True)
        if pattern in declared and part not in declared[pattern][1]
    ]
    if unknown:
        return (
            [
                f"`{part}` isn't a {noun} in this project. {_declared(platform, noun, valid)}."
                for part, noun, valid, _ in unknown
            ],
            [fix for *_, fix in unknown],
        )
    # A part that holds both, as `{system_or_domain}_{layer}` does, is never split at an
    # underscore to guess which half is wrong: the message lists the prefixes the project has.
    pairings = [
        ".".join(names.logical_prefix(platform.naming.style, system_or_domain, layer))
        for system_or_domain, layer in platform.pairings
    ]
    return (
        [
            f"`{'.'.join(prefix)}` isn't a Source System's or Domain's Layer in this project."
            f" Its Layers are written {_listed_items(pairings)}."
        ],
        [
            "Correct the name to one of these, or add its Source System to `systems:`, its"
            " Domain to `domains:` or its Layer to `naming.layers.models` in the Platform"
            " Contract."
        ],
    )


def _declared(platform: Platform, noun: str, valid: list[str]) -> str:
    """What the project declares for one part of a Logical Name."""
    if noun == "Layer":
        return f"Its {_listed(noun, valid)}"
    systems = [system.lower() for system in platform.systems]
    domains = [domain.lower() for domain in platform.domains]
    if not systems:
        return f"Its {_listed('Domain', domains)}"
    return f"Its {_listed('Source System', systems)}, and its {_listed('Domain', domains)}"


def _makers(project: Project, table: Table) -> str:
    """What makes a table in a Layer, and the folder it goes in."""
    platform = project.platform
    if table.layer in (layer.lower() for layer in platform.source_layers):
        return f"a Source in `systems/{table.system_or_domain}/{source_kind.FOLDER}/`"
    domain = f"domains/{table.system_or_domain}"
    model = f"a Gold Model in `{domain}/{model_kind.FOLDER}/{table.layer}/`"
    if table.layer == platform.seed_layer.lower():
        return f"{model} or a Seed in `{domain}/{seed_kind.FOLDER}/`"
    return model


def _listed(noun: str, items: list[str]) -> str:
    """`only Domain is sales`, or `Domains are sales, finance and shared`."""
    if len(items) == 1:
        return f"only {noun} is {items[0]}"
    return f"{noun}s are {_listed_items(items)}"


def _listed_items(items: list[str]) -> str:
    """`sales`, or `sales, finance and shared`."""
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _real_name(project: Project, file: str, real: sql.Found, table: Table) -> Diagnostic:
    logical = _logical(project, table)
    return error(
        "NSX205",
        file,
        f"{real.text} is a real table name, which names one Environment.",
        f"Use its Logical Name, {logical}, so the same SQL works in every Environment.",
        real.line,
    )


def _real_name_of_no_table(
    project: Project, file: str, real: sql.Found, table: Table
) -> Diagnostic:
    logical = _logical(project, table)
    return error(
        "NSX205",
        file,
        f"{real.text} is a real table name, and no table called {logical} is in this project.",
        f"Declare a Source, Seed or Gold Model called {logical}, or correct the name.",
        real.line,
    )


def _other_styles_shape(
    project: Project, file: str, written: sql.Found, style: str, table: Table
) -> Diagnostic:
    ours = project.platform.naming.style
    return error(
        "NSX214",
        file,
        f"{written.text} is a Logical Name under `{style}`, and this project's Naming Style is"
        f" `{ours}`.",
        f"Write it as {_logical(project, table)}, its Logical Name under `{ours}`.",
        written.line,
    )


def _file_read(file: str, found: sql.Found) -> Diagnostic:
    return error(
        "NSX206",
        file,
        f"{found.text} reads data that isn't a table in this project,"
        " so Nimblestax can't check it or point it at each Environment.",
        "A Gold Model reads tables. Declare a Source for these files"
        " and read its silver table by Logical Name.",
        found.line,
    )


def _raw_placeholder(file: str, found: sql.Found) -> Diagnostic:
    return error(
        "NSX207",
        file,
        f"{found.text} holds `${{`, so the pipeline could replace it with a setting's value,"
        " and a raw string can't hold the escape that stops it.",
        "Write it as an ordinary string, doubling each backslash, and Nimblestax escapes the `${`.",
        found.line,
    )


def _logical(project: Project, table: Table) -> str:
    """How the project writes a table's name, in its Naming Style."""
    return names.logical_name(project.platform.naming.style, table)


def _example(project: Project) -> str:
    """A Logical Name to show in a fix: the first Source System's silver `orders`, or with
    none, the first Domain's gold `orders`."""
    platform = project.platform
    if platform.systems:
        return _logical(project, Table(platform.systems[0], platform.source_layers[1], "orders"))
    return _logical(project, Table(platform.domains[0], platform.model_layers[0], "orders"))


def _unqualified(project: Project, file: str, name: sql.Found) -> Diagnostic:
    return error(
        "NSX201",
        file,
        f"`{name.text}` isn't a CTE or a Logical Name, so Nimblestax can't tell which table it"
        " reads.",
        f"Write the table as a Logical Name, such as {_example(project)},"
        " or define a CTE with this name.",
        name.line,
    )


def _unparseable(file: str, failure: sql.Unparseable) -> Diagnostic:
    return error(
        "NSX203",
        file,
        f"Nimblestax can't read this SQL, so it can't tell what it reads. {failure.reason}",
        "Make the file one Databricks SQL query that runs on its own.",
        failure.line,
    )


def _computed(project: Project, file: str, computed: sql.Found) -> Diagnostic:
    return error(
        "NSX204",
        file,
        f"{computed.text} builds a table name as the query runs,"
        " so Nimblestax can't see what it reads.",
        f"Write the table as a Logical Name, such as {_example(project)},"
        " so every read shows in review.",
        computed.line,
    )
