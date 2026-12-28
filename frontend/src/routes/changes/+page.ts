import type { PageLoad } from './$types';
import { loadChangesPage } from './data';

export const load: PageLoad = ({ url, fetch }) => {
	const { searchParams } = url;
	return loadChangesPage(
		{
			since: searchParams.get('since'),
			until: searchParams.get('until'),
			of: searchParams.get('of'),
			period: searchParams.get('period')
		},
		fetch
	);
};
