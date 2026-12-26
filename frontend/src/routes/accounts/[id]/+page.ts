import type { PageLoad } from './$types';
import { parseId } from '../data';
import { loadAccountPage } from '../pages';

export const load: PageLoad = ({ params, url, fetch }) =>
	loadAccountPage(parseId(params.id), parseId(url.searchParams.get('holding')), fetch);
