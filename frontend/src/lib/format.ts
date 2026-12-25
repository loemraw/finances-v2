/** Text for amounts and dates. Amounts are exact decimal strings and never become floats. */

const MINUS = '\u2212';
const LOCALE = 'en-US';

const knownCurrencies = new Set(Intl.supportedValuesOf('currency'));

function group(digits: string): string {
	return digits.replace(/\B(?=(\d{3})+$)/g, ',');
}

/** Money rounded to the currency's own number of decimals, or to `decimals` if that is more. */
function roundMoney(amount: string, code: string | null, decimals = 0): string {
	const known = code !== null && knownCurrencies.has(code);
	const style: Intl.NumberFormatOptions = known ? { style: 'currency', currency: code } : {};
	const own = known
		? (new Intl.NumberFormat(LOCALE, style).resolvedOptions().maximumFractionDigits ?? 2)
		: 2;
	const format = new Intl.NumberFormat(LOCALE, {
		...style,
		minimumFractionDigits: own,
		maximumFractionDigits: Math.max(own, decimals),
		signDisplay: 'negative'
	});
	const text = format.format(amount as Intl.StringNumericLiteral).replace('-', MINUS);
	return known || code === null ? text : `${text} ${code}`;
}

/** Money in the currency's own format, rounded half away from zero. */
export function formatMoney(amount: string, code: string | null): string {
	return roundMoney(amount, code);
}

/** Like formatMoney, but below 1 with up to four significant digits, so it never reads as zero. */
export function formatPrice(amount: string, code: string | null): string {
	const zeros = /^-?0?\.(0*)[1-9]/.exec(amount)?.[1];
	return roundMoney(amount, code, zeros === undefined ? 0 : zeros.length + 4);
}

/** A quantity with grouped thousands and every digit it has. */
export function formatQuantity(amount: string): string {
	const negative = amount.startsWith('-');
	const [whole = '', fraction] = (negative ? amount.slice(1) : amount).split('.');
	return `${negative ? MINUS : ''}${group(whole)}${fraction ? `.${fraction}` : ''}`;
}

/** "Dec 24, 2026", in the browser's time zone. */
export function formatDate(moment: string): string {
	return new Date(moment).toLocaleDateString(LOCALE, {
		month: 'short',
		day: 'numeric',
		year: 'numeric'
	});
}

/** "Dec 24" this year and "Dec 24, 2025" otherwise. */
export function formatRecentDate(moment: string): string {
	const date = new Date(moment);
	return date.getFullYear() === new Date().getFullYear()
		? date.toLocaleDateString(LOCALE, { month: 'short', day: 'numeric' })
		: formatDate(moment);
}

/** "A", "A and B", or "A, B, and C". */
export function formatList(items: string[]): string {
	return new Intl.ListFormat(LOCALE).format(items);
}
