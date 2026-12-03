"""Discovery, bounded SQL reads, and parameterized row mutations."""
import re
from typing import Any

import sqlglot
from sqlglot import exp

from hive_service.client import get_hive_client
from hive_service.publication import TABLES, current, enabled
from .config import Settings


def identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError("Invalid Hive identifier")
    return f"`{value}`"


def table_name(value: str, settings: Settings) -> str:
    parts = value.split(".")
    if len(parts) != 2 or parts[0].lower() not in settings.databases:
        raise ValueError("Use a fully qualified table in an accessible database")
    return ".".join(identifier(part) for part in parts)


def read_sql(sql: str, settings: Settings) -> str:
    trees = sqlglot.parse(sql, read="hive")
    if len(trees) != 1 or not isinstance(trees[0], (exp.Select, exp.SetOperation)):
        raise ValueError("Expected a single SELECT query")
    tree = trees[0]
    ctes = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for node in tree.walk():
        if isinstance(node, (exp.DDL, exp.DML, exp.Command, exp.Into, exp.Transform)):
            raise ValueError("Only read-only queries are supported")
        if isinstance(node, exp.Table):
            if not isinstance(node.this, exp.Identifier) or node.catalog:
                raise ValueError("Unsupported table reference")
            if not node.db and node.name.lower() in ctes:
                continue
            table_name(f"{node.db}.{node.name}", settings)
        if isinstance(node, exp.Anonymous) and node.name.lower() in {
            "reflect", "reflect2", "java_method", "in_file", "xpath", "xpath_string",
        }:
            raise ValueError("Unsupported Hive function")
    if tree.args.get("into") or re.search(r"\bTRANSFORM\s*\(", sql, re.I):
        raise ValueError("Unsupported query clause")
    return tree.sql(dialect="hive")


def mutation_sql(operation: dict, settings: Settings) -> tuple[str, list[Any]]:
    table = operation["table"]
    if table.lower() not in settings.writable_tables:
        raise ValueError("Table is outside the configured writable table list")
    target = table_name(table, settings)
    action = operation["action"]
    values = operation.get("values", {})
    where = operation.get("where", {})
    for value in [*values.values(), *where.values()]:
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ValueError("Mutation values must be scalar")
    if action == "insert":
        if not values or where:
            raise ValueError("INSERT requires values and no filter")
        columns = ", ".join(identifier(key) for key in values)
        placeholders = ", ".join(["%s"] * len(values))
        return f"INSERT INTO {target} ({columns}) VALUES ({placeholders})", list(values.values())
    if not where:
        raise ValueError("UPDATE and DELETE require a nonempty equality filter")
    conditions = " AND ".join(
        f"{identifier(key)} IS NULL" if value is None else f"{identifier(key)} = %s"
        for key, value in where.items()
    )
    params = [value for value in where.values() if value is not None]
    if action == "delete" and not values:
        return f"DELETE FROM {target} WHERE {conditions}", params
    if action == "update" and values:
        assignments = ", ".join(f"{identifier(key)} = %s" for key in values)
        return f"UPDATE {target} SET {assignments} WHERE {conditions}", [*values.values(), *params]
    raise ValueError("Invalid Hive mutation")


class HiveTools:
    def __init__(self, settings: Settings, client_factory=get_hive_client):
        self.settings = settings
        self.client_factory = client_factory

    def databases(self):
        client = self.client_factory()
        publication = current(client)
        rows = client.query("SHOW DATABASES")
        return [name for row in rows for name in row.values()
                if str(name).lower() in self.settings.databases
                and (not publication or str(name).lower() not in {"game_review_upload", "game_review_raw"})]

    @staticmethod
    def target(publication, db, table):
        if publication and db.lower() in {"game_review_upload", "game_review_raw"}:
            raise ValueError("Historical delivery tables are unavailable while an upload batch is active")
        return publication.target(db, table) if publication else (db, table)

    def tables(self, database: str):
        if database.lower() not in self.settings.databases:
            raise ValueError("Database is outside the accessible databases")
        client = self.client_factory()
        publication = current(client)
        if publication and database.lower() in TABLES:
            return [{"tab_name": table} for table in sorted(publication.tables(database.lower()))]
        self.target(publication, database, "")
        return client.query(f"SHOW TABLES IN {identifier(database)}")

    def schema(self, table: str):
        table_name(table, self.settings)
        client = self.client_factory()
        target = self.target(current(client), *table.split("."))
        return client.query("DESCRIBE " + ".".join(map(identifier, target)))

    def query(self, sql: str):
        return self.query_with_batch(sql)[0]

    def query_with_batch(self, sql: str):
        sql = read_sql(sql, self.settings)
        client = self.client_factory()
        publication = current(client)
        if publication:
            tree = sqlglot.parse_one(sql, read="hive")
            for table in tree.find_all(exp.Table):
                if table.db:
                    database, name = self.target(publication, table.db, table.name)
                    table.set("db", exp.to_identifier(database, quoted=True))
                    table.set("this", exp.to_identifier(name, quoted=True))
            for column in tree.find_all(exp.Column):
                if column.db and column.table and column.db.lower() in TABLES:
                    database, _ = self.target(publication, column.db, column.table)
                    column.set("db", exp.to_identifier(database, quoted=True))
            sql = tree.sql(dialect="hive")
        return client.query(sql, max_rows=self.settings.max_rows), publication.batch if publication else "v1"

    def prepare(self, operation: dict):
        db = operation["table"].split(".")[0].lower()
        if db.startswith("steam_batch_") or (enabled() and (db in TABLES or db in {"game_review_raw", "game_review_upload"})):
            raise ValueError("Business dataset tables are managed by the administrator publisher")
        sql, params = mutation_sql(operation, self.settings)
        return {"sql": sql, "parameters": params}

    def mutate(self, operation: dict):
        prepared = self.prepare(operation)
        self.client_factory().execute(prepared["sql"], prepared["parameters"])
        return {"status": "completed", "table": operation["table"], "action": operation["action"]}
