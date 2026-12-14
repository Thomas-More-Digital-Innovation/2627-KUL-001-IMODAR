import { describe, expect, it } from 'vitest';
import { changedSettings, groupFields, sameIds, userStudyGrants, visibleTo } from './access';
import type { RoleLevel, StudyField } from './api/access';

const levels: RoleLevel[] = [
  { role: 'intern', level: 1 },
  { role: 'researcher', level: 3 },
  { role: 'admin', level: 6 },
];

function field(key: string, extra: Partial<StudyField> = {}): StudyField {
  return {
    key,
    kind: 'column',
    label: key,
    default_level: 2,
    level: null,
    ...extra,
  };
}

describe('visibleTo', () => {
  it('uses the default level when the study sets none', () => {
    expect(visibleTo({ key: 'a', level: null }, 2, levels)).toEqual(['researcher', 'admin']);
  });

  it('uses the study level over the default', () => {
    expect(visibleTo({ key: 'a', level: 1 }, 4, levels)).toEqual(['intern', 'researcher', 'admin']);
    expect(visibleTo({ key: 'a', level: 5 }, 1, levels)).toEqual(['admin']);
  });

  it('hides fields from roles without a known level', () => {
    expect(visibleTo({ key: 'a', level: 1 }, 1, [])).toEqual(['admin']);
  });
});

describe('changedSettings', () => {
  it('returns only fields whose level changed', () => {
    const fields = [field('a'), field('b', { level: 3 }), field('c')];
    const drafts = {
      a: { key: 'a', level: 4 },
      b: { key: 'b', level: 3 },
      c: { key: 'c', level: null },
    };
    expect(changedSettings(fields, drafts)).toEqual([drafts.a]);
  });
});

describe('userStudyGrants', () => {
  it('keeps overlapping studies in both role and personal grants', () => {
    expect(
      userStudyGrants({
        role_study_ids: ['IMO-901'],
        study_ids: ['IMO-901', 'IMO-902'],
      }),
    ).toEqual({
      viaRole: new Set(['IMO-901']),
      personal: ['IMO-901', 'IMO-902'],
    });
  });

  it('deduplicates ids and handles users with only personal, only role, or no grants', () => {
    expect(userStudyGrants({ role_study_ids: [], study_ids: ['IMO-902', 'IMO-902'] })).toEqual({
      viaRole: new Set(),
      personal: ['IMO-902'],
    });
    expect(userStudyGrants({ role_study_ids: ['IMO-901'], study_ids: [] })).toEqual({
      viaRole: new Set(['IMO-901']),
      personal: [],
    });
    expect(userStudyGrants({ role_study_ids: [], study_ids: [] })).toEqual({
      viaRole: new Set(),
      personal: [],
    });
  });
});

describe('sameIds', () => {
  it('compares study id lists regardless of order', () => {
    expect(sameIds(['IMO-901', 'IMO-902'], ['IMO-902', 'IMO-901'])).toBe(true);
    expect(sameIds(['IMO-901'], ['IMO-901', 'IMO-902'])).toBe(false);
  });
});

describe('groupFields', () => {
  it('groups matches by kind in a fixed order and drops empty groups', () => {
    const fields = [
      field('modality:imaging', { kind: 'modality', label: 'Imaging' }),
      field('column:omop.person.birth_date', { label: 'Birth date' }),
      field('concept:4', { kind: 'concept', label: 'Age' }),
    ];
    expect(groupFields(fields, '').map((group) => group.label)).toEqual([
      'Columns',
      'Concepts',
      'Modalities',
    ]);
    const searched = groupFields(fields, ' BIRTH ');
    expect(searched).toHaveLength(1);
    expect(searched[0].fields.map((entry) => entry.label)).toEqual(['Birth date']);
  });
});
