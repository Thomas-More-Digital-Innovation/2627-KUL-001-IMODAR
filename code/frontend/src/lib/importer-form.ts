/**
 * Turns an importer plug-in's options JSON Schema into form fields, so a new importer needs no
 * frontend code. Widgets are named by `x-widget` hints (see imodar/ingest/importer.py).
 */

export const WIDGETS = [
  'sheet',
  'column',
  'concept',
  'value-map',
  'analyte-map',
  'column-mapping',
] as const;
export type Widget = (typeof WIDGETS)[number];
export type FieldKind = 'text' | 'number' | 'integer' | 'boolean' | 'enum' | Widget;

export interface FormField {
  name: string;
  label: string;
  description?: string;
  kind: FieldKind;
  required: boolean;
  nullable: boolean;
  choices: string[];
  sheetField?: string;
  /** Resolved schema of map values, for widgets that edit objects. */
  itemSchema?: JsonSchema;
}

export interface JsonSchema {
  type?: string | string[];
  title?: string;
  description?: string;
  enum?: unknown[];
  const?: unknown;
  default?: unknown;
  anyOf?: JsonSchema[];
  $ref?: string;
  $defs?: Record<string, JsonSchema>;
  properties?: Record<string, JsonSchema>;
  additionalProperties?: JsonSchema | boolean;
  required?: string[];
  [hint: `x-${string}`]: unknown;
}

/** Follows `$ref`s into the root schema's `$defs`. */
export function resolve(schema: JsonSchema, root: JsonSchema): JsonSchema {
  if (!schema.$ref) return schema;
  const name = schema.$ref.split('/').pop() ?? '';
  return resolve(root.$defs?.[name] ?? {}, root);
}

function unwrap(schema: JsonSchema, root: JsonSchema): { inner: JsonSchema; nullable: boolean } {
  const options = (schema.anyOf ?? [schema]).map((option) => resolve(option, root));
  const concrete = options.filter((option) => option.type !== 'null');
  return { inner: concrete[0] ?? {}, nullable: concrete.length < options.length };
}

function kindOf(name: string, schema: JsonSchema, inner: JsonSchema): FieldKind {
  const hint = schema['x-widget'];
  if (typeof hint === 'string') {
    if ((WIDGETS as readonly string[]).includes(hint)) return hint as Widget;
    console.warn(`Unknown widget '${hint}' for '${name}'; showing a plain input.`);
  }
  if (inner.enum) return 'enum';
  if (inner.type === 'boolean') return 'boolean';
  if (inner.type === 'integer') return 'integer';
  if (inner.type === 'number') return 'number';
  return 'text';
}

export function formFields(root: JsonSchema): FormField[] {
  const required = new Set(root.required ?? []);
  return Object.entries(root.properties ?? {}).map(([name, schema]) => {
    const { inner, nullable } = unwrap(schema, root);
    const items =
      typeof inner.additionalProperties === 'object' ? inner.additionalProperties : null;
    const sheetField = schema['x-sheet-field'];
    return {
      name,
      label: schema.title ?? name,
      description: schema.description,
      kind: kindOf(name, schema, inner),
      required: required.has(name),
      nullable,
      choices: (inner.enum ?? []).map(String),
      sheetField: typeof sheetField === 'string' ? sheetField : undefined,
      itemSchema: items ? resolve(items, root) : undefined,
    };
  });
}

/** Initial options: every default the schema declares. */
export function defaults(root: JsonSchema): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const [name, schema] of Object.entries(root.properties ?? {})) {
    if ('default' in schema) values[name] = structuredClone(schema.default);
  }
  return values;
}

/** Target choices of the column-mapping widget, read from the importer's own schema. */
export function targetChoices(itemSchema: JsonSchema | undefined, root: JsonSchema): string[] {
  const target = itemSchema?.properties?.target;
  return target ? (unwrap(target, root).inner.enum?.map(String) ?? []) : [];
}

/** Shape of one value of the `column-mapping` widget (ColumnMapping in clinical_wide.py). */
export interface ColumnMapping {
  target: string;
  concept_id?: number | null;
  unit?: string | null;
  value_type?: string;
  value_map?: Record<string, string | null> | null;
  concept_map?: Record<string, number | null> | null;
  zero_is_null?: boolean;
}

export const CONCEPT_TARGETS = ['measurement', 'observation'];

/** Notes key of one value in a column's concept map; mirrors the backend's `value_note_key`. */
export function valueNoteKey(column: string, value: string): string {
  return `${column}: ${value}`;
}

/** The notes of one column's values, keyed by value. */
export function valueNotes<T>(notes: Record<string, T>, column: string): Record<string, T> {
  const prefix = valueNoteKey(column, '');
  return Object.fromEntries(
    Object.entries(notes)
      .filter(([key]) => key.startsWith(prefix))
      .map(([key, note]) => [key.slice(prefix.length), note]),
  );
}
export const MAPPED_TARGETS = [
  'person.gender',
  'person.cohort_group',
  'observation',
  'specimen.type',
  'variant.gene_symbol',
  'variant.variant_type',
  'variant.cnv_status',
  'variant.fusion_gene',
  'variant.ngs_panel',
];

/** Fresh mappings for the columns of a sheet, keeping what the admin already chose. */
export function mappingsFor(
  columns: string[],
  current: Record<string, ColumnMapping>,
  idColumn?: string,
): Record<string, ColumnMapping> {
  const next: Record<string, ColumnMapping> = {};
  for (const column of columns) {
    if (column !== idColumn) next[column] = current[column] ?? { target: 'ignore' };
  }
  return next;
}

/** Rewrites a map editor's rows to the stored object: blank means unmapped, `null` means dropped. */
export function toValueMap<T>(rows: [string, T | null | undefined][]): Record<string, T | null> {
  const map: Record<string, T | null> = {};
  for (const [key, value] of rows) {
    if (value !== undefined && value !== '') map[key] = value;
  }
  return map;
}

function isEmpty(value: unknown): boolean {
  return (
    value === undefined ||
    value === null ||
    value === '' ||
    (typeof value === 'object' && Object.keys(value as object).length === 0)
  );
}

/**
 * Fills in a suggestion without overwriting what the admin already chose: a column that is mapped
 * (not 'ignore') and an analyte that has a concept keep their values. A diagnosis column only gains
 * the values the admin has not mapped or dropped yet.
 */
export function mergeSuggestion(
  root: JsonSchema,
  current: Record<string, unknown>,
  suggested: Record<string, unknown>,
): Record<string, unknown> {
  const kinds = new Map(formFields(root).map((field) => [field.name, field.kind]));
  const merged: Record<string, unknown> = { ...current };
  for (const [name, value] of Object.entries(suggested)) {
    const mine = current[name];
    const kind = kinds.get(name);
    if (kind === 'column-mapping' && mine && value) {
      const columns = { ...(value as Record<string, ColumnMapping>) };
      for (const [column, mapping] of Object.entries(mine as Record<string, ColumnMapping>)) {
        const offered = columns[column];
        if (mapping.target === 'condition' && offered?.target === 'condition') {
          columns[column] = {
            ...mapping,
            concept_map: { ...offered.concept_map, ...mapping.concept_map },
          };
        } else if (mapping.target !== 'ignore') columns[column] = mapping;
      }
      merged[name] = columns;
    } else if (kind === 'analyte-map' && mine && value) {
      merged[name] = { ...(value as object), ...(mine as object) };
    } else if (isEmpty(mine)) {
      merged[name] = value;
    }
  }
  return merged;
}

/** A dry-run error located in one file mapping, as the backend reports it. */
export interface Problem {
  entry?: number | null;
  option?: string | null;
  item?: string | null;
  message: string;
}

/** Element id of a mapping, a setting in it, or a column or analyte in that setting. */
export function problemId(entry: number, option?: string | null, item?: string | null): string {
  return ['mapping', entry, option, item]
    .filter((part) => part !== undefined && part !== null)
    .map((part) => encodeURIComponent(String(part)))
    .join('-');
}

/** Messages per column or analyte of one setting. */
export function problemsByItem(problems: Problem[], option: string): Record<string, string[]> {
  const grouped: Record<string, string[]> = {};
  for (const problem of problems) {
    if (problem.option === option && problem.item) {
      (grouped[problem.item] ??= []).push(problem.message);
    }
  }
  return grouped;
}
