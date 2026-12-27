import type { PageLoad } from './$types';
import { loadFlowPage } from './data';

export const load: PageLoad = ({ url, fetch }) => loadFlowPage(url.searchParams, fetch);
