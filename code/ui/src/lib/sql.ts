// Reading the query text for name suggestions, and the checks of the mock API.
// The real validation is AST-based (sqlglot) in the Ingestion API, see ADR-0005.

import type { SqlValidation } from '@/api/types'

export function stripComments(query: string) {
  return query.replace(/--[^\n]*/g, ' ').replace(/\/\*[\s\S]*?\*\//g, ' ')
}

/** The last name part of the first table in FROM, for example `customers` in `dbo.customers`. */
export function firstTable(query: string): string | undefined {
  const table = stripComments(query).match(/\bfrom\s+([\w.[\]"`]+)/i)?.[1]
  return table?.replace(/[[\]"`]/g, '').split('.').pop()
}

/** What the runner can read: columns or * from one table. */
const PLAIN_SELECT = /^\s*select\s+(\*|[\w$`"[\]]+(\s*,\s*[\w$`"[\]]+)*)\s+from\s+[\w$.`"[\]]+\s*;?\s*$/i

export function checkSql(query: string): SqlValidation {
  if (!PLAIN_SELECT.test(query)) {
    const message = 'The runner reads only SELECT <columns> FROM <table or view>: no WHERE, JOIN, alias, expression or comment'
    return { ok: false, issues: [{ severity: 'error', message }] }
  }
  const star = /^\s*select\s+\*/i.test(query)
  const message = 'SELECT * changes the output when the source table changes; list the columns'
  return { ok: true, issues: star ? [{ severity: 'warning', message }] : [] }
}
