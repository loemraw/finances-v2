import type { PageLoad } from './$types';
import { loadHistoryPage } from './changes';

export const load: PageLoad = ({ fetch }) => loadHistoryPage(fetch);
