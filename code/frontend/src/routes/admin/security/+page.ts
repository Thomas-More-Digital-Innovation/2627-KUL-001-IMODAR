import { loadSessions } from '#lib/api/auth.ts';
import type { PageLoad } from './$types';

export const load: PageLoad = ({ fetch }) => loadSessions(fetch);
