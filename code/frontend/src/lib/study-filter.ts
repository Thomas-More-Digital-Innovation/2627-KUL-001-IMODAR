import type { Study } from './api/client.ts';

/** The studies whose ID, name, condition, design, modalities or description contain every word of `query`. */
export function filterStudies(studies: Study[], query: string): Study[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return studies;
  return studies.filter((study) => {
    const text = [
      study.study_id,
      study.study_name,
      study.target_condition,
      study.protocol_type,
      study.modalities,
      study.description,
    ]
      .join(' ')
      .toLowerCase();
    return words.every((word) => text.includes(word));
  });
}
