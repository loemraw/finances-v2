import type { PageLoad } from './$types';
import { parseId } from '../../data';
import { loadEditPage } from '../../pages';

export const load: PageLoad = ({ params, fetch }) => loadEditPage(parseId(params.id), fetch);
