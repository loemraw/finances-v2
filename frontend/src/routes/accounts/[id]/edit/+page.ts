import type { PageLoad } from './$types';
import { loadEditPage } from '../../pages';

export const load: PageLoad = ({ params, fetch }) => loadEditPage(params.id, fetch);
