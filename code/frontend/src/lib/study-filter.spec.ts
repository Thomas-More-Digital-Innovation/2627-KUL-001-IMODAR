import { describe, expect, it } from 'vitest';
import type { Study } from './api/client';
import { filterStudies } from './study-filter';

const study = (overrides: Partial<Study>): Study => ({
  study_id: 'IMO-001',
  study_name: 'Cytokines',
  target_condition: null,
  protocol_type: null,
  description: null,
  modalities: '',
  n_participants: null,
  n_cases: null,
  n_controls: null,
  files: [],
  ...overrides,
});

describe('filterStudies', () => {
  const studies = [
    study({ study_id: 'IMO-001', target_condition: 'Ovarian cancer', modalities: 'luminex' }),
    study({ study_id: 'IMO-002', study_name: 'Longitudinal', description: 'Serum mass spec' }),
  ];

  it('keeps every study for a blank query', () => {
    expect(filterStudies(studies, '  ')).toEqual(studies);
  });

  it('matches all words across fields, ignoring case', () => {
    expect(filterStudies(studies, 'ovarian LUMINEX').map((s) => s.study_id)).toEqual(['IMO-001']);
    expect(filterStudies(studies, 'serum imo-002').map((s) => s.study_id)).toEqual(['IMO-002']);
    expect(filterStudies(studies, 'ovarian serum')).toEqual([]);
  });
});
