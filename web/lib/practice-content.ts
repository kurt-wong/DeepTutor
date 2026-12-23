/** Older generated stems sometimes put a fenced block directly after prose. */
export function practiceMarkdown(content: string): string {
  return content.replace(/([^\n])(```[\w+-]*[ \t]*\r?\n)/g, "$1\n\n$2");
}

/** Whether imported question content contains an HTML table to render.
 *
 * The Markdown renderer sanitizes HTML through its existing allow-list; the
 * question-stem/option surfaces only enable HTML when a table is present so
 * ordinary imported questions stay on the non-HTML path.
 */
export function hasHtmlTable(content: string): boolean {
  return /<table(?:\s|>)/i.test(content || "");
}
