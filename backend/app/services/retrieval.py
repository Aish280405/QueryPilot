"""Schema-aware retrieval: pick the tables relevant to a question and describe only those to the model.

Scoring is lexical (table/column names, descriptions, sample values) so it costs no LLM quota and is
deterministic. Foreign-key neighbours of the best matches are added so joins stay possible.
"""
import re

from app.services.context import SchemaContext

SMALL_SCHEMA_TABLES = 8  # at or below this, describe every table
TOP_K = 5
MAX_TABLES = 10

_STOP = {
    "the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "by", "with", "per", "is", "are", "was", "were",
    "what", "which", "who", "how", "many", "much", "show", "me", "list", "give", "get", "find", "all", "each",
    "from", "than", "that", "this", "these", "those", "top", "most", "least", "last", "first", "number", "total",
    "do", "does", "did", "have", "has", "had", "it", "its", "their", "our", "my", "i", "we", "them", "about",
}
_SYNONYMS = {
    "revenue": ["total", "amount", "price", "sale"],
    "sale": ["total", "amount", "order", "price"],
    "spend": ["total", "amount", "order"],
    "spent": ["total", "amount", "order"],
    "income": ["total", "amount"],
    "client": ["customer"],
    "buyer": ["customer"],
    "purchase": ["order"],
    "bought": ["order"],
    "item": ["product"],
    "churn": ["active", "customer"],
    "churned": ["active", "customer"],
}


def _stem(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP and len(w) > 1]


def _question_terms(question: str) -> set[str]:
    terms = set(tokenize(question))
    for term in list(terms):
        terms.update(_SYNONYMS.get(term, []))
    return terms


def select_tables(ctx: SchemaContext, question: str, previous_tables: set[str] | None = None) -> list[str]:
    all_tables = [t.name for t in ctx.info.tables]
    if len(all_tables) <= SMALL_SCHEMA_TABLES:
        return all_tables

    terms = _question_terms(question)
    scores: dict[str, float] = {name: 0.0 for name in all_tables}

    for table in ctx.info.tables:
        name_tokens = set(tokenize(table.name))
        scores[table.name] += 3 * len(terms & name_tokens)
        scores[table.name] += 1 * len(terms & set(tokenize(table.comment or "")))
        for col in table.columns:
            scores[table.name] += 2 * len(terms & set(tokenize(col.name)))
            scores[table.name] += 1 * len(terms & set(tokenize(col.comment or "")))

    for entry in ctx.entries:
        sample_tokens = {tok for v in entry.sample_values for tok in tokenize(v)}
        scores[entry.table] += 1.5 * len(terms & sample_tokens)
        scores[entry.table] += 0.5 * len(terms & set(tokenize(entry.description)))

    ranked = [n for n, s in sorted(scores.items(), key=lambda kv: -kv[1]) if s > 0][:TOP_K]
    chosen: list[str] = list(ranked)

    for name in sorted(previous_tables or set()):
        if name in scores and name not in chosen:
            chosen.append(name)

    if not chosen:  # nothing matched: fall back to the biggest tables rather than an empty prompt
        chosen = [t.name for t in sorted(ctx.info.tables, key=lambda t: -(t.estimated_rows or 0))[:TOP_K]]

    for rel in ctx.info.relationships:  # one hop along foreign keys so joins are possible
        if len(chosen) >= MAX_TABLES:
            break
        if rel.from_table in chosen and rel.to_table not in chosen:
            chosen.append(rel.to_table)
        elif rel.to_table in chosen and rel.from_table not in chosen:
            chosen.append(rel.from_table)
    return chosen[:MAX_TABLES]


def describe_schema(ctx: SchemaContext, tables: list[str]) -> str:
    selected = set(tables)
    entries = {(e.table, e.column): e for e in ctx.entries}
    schema = ctx.info.schema_name
    lines: list[str] = []

    for table in ctx.info.tables:
        if table.name not in selected:
            continue
        rows = f" (~{table.estimated_rows} rows)" if table.estimated_rows else ""
        comment = f" -- {table.comment}" if table.comment else ""
        lines.append(f"TABLE {table.name}{rows}{comment}")
        for col in table.columns:
            entry = entries.get((table.name, col.name))
            bits = [col.type]
            if col.is_primary_key:
                bits.append("PRIMARY KEY")
            if not col.nullable:
                bits.append("NOT NULL")
            line = f"  {col.name} {' '.join(bits)}"
            notes = []
            if entry and entry.description:
                notes.append(entry.description)
            if entry and entry.sample_values:
                notes.append("e.g. " + ", ".join(repr(v) for v in entry.sample_values[:4]))
            if notes:
                line += " -- " + " ".join(notes)
            lines.append(line)

    rels = [r for r in ctx.info.relationships if r.from_table in selected and r.to_table in selected]
    if rels:
        lines.append("RELATIONSHIPS (join keys)")
        for r in rels:
            tag = "" if r.kind == "declared" else " (inferred from names)"
            lines.append(f"  {r.from_table}.{', '.join(r.from_columns)} -> {r.to_table}.{', '.join(r.to_columns)}{tag}")

    if schema != "public":
        lines.append(f"All tables live in schema '{schema}'; qualify names as {schema}.table.")
    return "\n".join(lines)
