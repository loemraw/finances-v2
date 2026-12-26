import type { PageLoad } from './$types';
import { loadBanksPage } from './data';

export const load: PageLoad = ({ fetch }) => loadBanksPage(fetch);
