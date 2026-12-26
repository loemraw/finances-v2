import type { PageLoad } from './$types';
import { loadAccountPage } from '../pages';

export const load: PageLoad = ({ params, url, fetch }) =>
	loadAccountPage(params.id, url.searchParams.get('holding'), fetch);
