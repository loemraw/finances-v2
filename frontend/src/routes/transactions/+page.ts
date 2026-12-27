import type { PageLoad } from './$types';
import { loadListPage } from './data';

export const load: PageLoad = ({ fetch, url }) =>
	loadListPage(url.searchParams.get('q')?.trim() ?? '', url.searchParams.get('for'), fetch);
