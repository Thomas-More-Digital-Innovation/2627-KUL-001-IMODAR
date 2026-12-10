import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';
import {
  defaults,
  formFields,
  mappingsFor,
  mergeSuggestion,
  valueNoteKey,
  valueNotes,
  problemId,
  problemsByItem,
  targetChoices,
  toValueMap,
  WIDGETS,
  type JsonSchema,
} from './importer-form';

// Shaped like Pydantic's output for ClinicalWideOptions.
const schema: JsonSchema = {
  $defs: {
    ColumnMapping: {
      properties: {
        target: { enum: ['ignore', 'measurement'], type: 'string', default: 'ignore' },
      },
    },
  },
  properties: {
    sheet: { anyOf: [{ type: 'string' }, { type: 'null' }], default: null, 'x-widget': 'sheet' },
    id_column: {
      type: 'string',
      title: 'Id Column',
      'x-widget': 'column',
      'x-sheet-field': 'sheet',
    },
    columns: {
      type: 'object',
      additionalProperties: { $ref: '#/$defs/ColumnMapping' },
      'x-widget': 'column-mapping',
    },
    zero: { type: 'boolean', default: false },
    shape: { enum: ['a', 'b'], type: 'string' },
    exotic: { type: 'string', 'x-widget': 'colour-wheel' },
  },
  required: ['id_column'],
};

describe('formFields', () => {
  it('maps schema properties and widget hints to fields', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const fields = Object.fromEntries(formFields(schema).map((field) => [field.name, field]));
    expect(fields.sheet).toMatchObject({ kind: 'sheet', nullable: true, required: false });
    expect(fields.id_column).toMatchObject({
      kind: 'column',
      label: 'Id Column',
      required: true,
      sheetField: 'sheet',
    });
    expect(fields.zero.kind).toBe('boolean');
    expect(fields.shape).toMatchObject({ kind: 'enum', choices: ['a', 'b'] });
    expect(fields.exotic.kind).toBe('text');
    expect(warn).toHaveBeenCalledOnce();
    expect(targetChoices(fields.columns.itemSchema, schema)).toEqual(['ignore', 'measurement']);
  });

  it('collects defaults without sharing objects', () => {
    expect(defaults(schema)).toEqual({ sheet: null, zero: false });
  });
});

describe('mapping helpers', () => {
  it('keeps chosen mappings and skips the patient ID column', () => {
    const next = mappingsFor(['ID', 'A', 'B'], { A: { target: 'measurement' } }, 'ID');
    expect(next).toEqual({ A: { target: 'measurement' }, B: { target: 'ignore' } });
  });

  it('drops blank rows but keeps explicit nulls', () => {
    expect(
      toValueMap([
        ['Ja', 'Yes'],
        ['?', ''],
        ['Geen', null],
      ]),
    ).toEqual({
      Ja: 'Yes',
      Geen: null,
    });
  });
});

it('knows every widget the backend can ask for', () => {
  const source = readFileSync(
    new URL('../../../backend/imodar/ingest/importer.py', import.meta.url),
    'utf8',
  );
  const literal = /^Widget = Literal\[(.*)\]$/m.exec(source)?.[1] ?? '';
  const backend = [...literal.matchAll(/"([^"]+)"/g)].map((match) => match[1]);
  expect(backend.length).toBeGreaterThan(0);
  expect([...WIDGETS].sort()).toEqual(backend.sort());
});

describe('mergeSuggestion', () => {
  it('fills gaps but keeps what the admin chose', () => {
    const merged = mergeSuggestion(
      schema,
      {
        id_column: 'Mine',
        columns: { A: { target: 'measurement', concept_id: 1 }, B: { target: 'ignore' } },
      },
      {
        sheet: 'Data',
        id_column: 'ID',
        columns: { A: { target: 'observation' }, B: { target: 'measurement', concept_id: 2 } },
      },
    );
    expect(merged).toEqual({
      sheet: 'Data',
      id_column: 'Mine',
      columns: {
        A: { target: 'measurement', concept_id: 1 },
        B: { target: 'measurement', concept_id: 2 },
      },
    });
  });
});

describe('diagnosis suggestions', () => {
  it('fill only the values the admin left open', () => {
    const merged = mergeSuggestion(
      schema,
      { columns: { D: { target: 'condition', concept_map: { A: 1, B: null } } } },
      { columns: { D: { target: 'condition', concept_map: { A: 9, B: 9, C: 3 } } } },
    );
    expect(merged.columns).toEqual({
      D: { target: 'condition', concept_map: { A: 1, B: null, C: 3 } },
    });
  });

  it('are found per value', () => {
    const notes = { D: 'column', [valueNoteKey('D', 'A')]: 'a', [valueNoteKey('E', 'A')]: 'other' };
    expect(valueNotes(notes, 'D')).toEqual({ A: 'a' });
  });
});

describe('problem locations', () => {
  it('builds stable ids and groups messages per column', () => {
    expect(problemId(0, 'columns', 'CRP mg/L')).toBe('mapping-0-columns-CRP%20mg%2FL');
    expect(problemId(2)).toBe('mapping-2');
    const grouped = problemsByItem(
      [
        { option: 'columns', item: 'A', message: 'x' },
        { option: 'columns', item: 'A', message: 'y' },
        { option: 'id_column', message: 'z' },
      ],
      'columns',
    );
    expect(grouped).toEqual({ A: ['x', 'y'] });
  });
});
