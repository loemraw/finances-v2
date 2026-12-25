import type { PageLoad } from './$types';
import { loadNewPage } from '../pages';

export const load: PageLoad = ({ fetch }) => loadNewPage(fetch);
