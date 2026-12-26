import type { PageLoad } from './$types';
import { loadNewPage } from '../data';

export const load: PageLoad = ({ fetch }) => loadNewPage(fetch);
