const NAMES: Record<string, string> = {
	'expenses:unknown': 'Unknown spending',
	'income:unknown': 'Unknown income'
};

/** What to call the category of what has none. There's one for each direction, of the same name. */
export function unknownName(id: string): string | undefined {
	return NAMES[id.toLowerCase()];
}
