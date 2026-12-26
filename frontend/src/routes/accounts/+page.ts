import type { PageLoad } from './$types';
import { loadListPage } from './pages';

export const load: PageLoad = ({ fetch }) => loadListPage(fetch);
