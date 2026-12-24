import { FileSpreadsheet } from "lucide-react";
import mariadb from "@/assets/brands/mariadb.svg";
import sqlServer from "@/assets/brands/microsoft-sql-server.svg";
import mongo from "@/assets/brands/mongo.svg";
import mysql from "@/assets/brands/mysql.svg";
import postgresql from "@/assets/brands/postgresql.svg";
import type { Connection, Connector } from "@/lib/api";
import { LogoTile } from "@/ui/logo-tile";

export const KINDS: { id: Connector; name: string; logo: string; port: string; user: string }[] = [
  { id: "postgres", name: "PostgreSQL", logo: postgresql, port: "5432", user: "postgres" },
  { id: "mysql", name: "MySQL", logo: mysql, port: "3306", user: "root" },
  { id: "mariadb", name: "MariaDB", logo: mariadb, port: "3306", user: "root" },
  { id: "sqlserver", name: "SQL Server", logo: sqlServer, port: "1433", user: "sa" },
  { id: "mongodb", name: "MongoDB", logo: mongo, port: "27017", user: "" },
];
export const kindOf = (id: Connector) => KINDS.find((k) => k.id === id);
export const kindName = (id: Connector) => kindOf(id)?.name ?? "Files";

export const emptyConnection = (id: Connector): Connection => ({
  mode: "fields", uri: "", host: "localhost", port: kindOf(id)?.port ?? "", database: "", chosenDatabase: "", username: "", password: "",
  defaultSchema: id === "postgres" ? "public" : id === "sqlserver" ? "dbo" : "", sslMode: "prefer", caCert: "", clientCert: "", authMechanism: "DEFAULT", srv: false, authSource: "admin",
});

export function KindMark({ kind }: { kind: Connector }) {
  return <LogoTile logo={kindOf(kind)?.logo} icon={FileSpreadsheet} accent />;
}
