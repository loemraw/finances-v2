import type { PageLoad } from './$types';
import { loadBudgetPage } from './data';

export const load: PageLoad = ({ url, fetch }) =>
	loadBudgetPage(url.searchParams.get('month'), fetch);
