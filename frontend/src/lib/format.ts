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

/** What something changed by: money in its currency's own format, anything else as a quantity. */
export function formatChange(quantity: string, asset: string): string {
	return knownCurrencies.has(asset)
		? formatMoney(quantity, asset)
		: `${formatQuantity(quantity)} ${asset}`;
}

/** Every digit of an amount and its asset, "300.00 USD". Money has all its usual decimals. */
export function formatAmount(quantity: string, asset: string): string {
	const [whole = '', fraction = ''] = quantity.split('.');
	const usual = knownCurrencies.has(asset)
		? (new Intl.NumberFormat(LOCALE, { style: 'currency', currency: asset }).resolvedOptions()
				.maximumFractionDigits ?? 2)
		: 0;
	const decimals = fraction.padEnd(usual, '0');
	return `${formatQuantity(decimals ? `${whole}.${decimals}` : whole)} ${asset}`;
}

/** A moment in the browser's time zone. A day without a time is the same day everywhere. */
function readDate(text: string): Date {
	return new Date(/^\d{4}-\d{2}-\d{2}$/.test(text) ? `${text}T00:00:00` : text);
}

/** "Dec 24, 2026", in the browser's time zone. */
export function formatDate(moment: string): string {
	return readDate(moment).toLocaleDateString(LOCALE, {
		month: 'short',
		day: 'numeric',
		year: 'numeric'
	});
}

/** "Dec 24" this year and "Dec 24, 2025" otherwise. */
export function formatRecentDate(moment: string): string {
	const date = readDate(moment);
	return date.getFullYear() === new Date().getFullYear()
		? date.toLocaleDateString(LOCALE, { month: 'short', day: 'numeric' })
		: formatDate(moment);
}

/** "Dec 24, 2026, 3:05 PM", in the browser's time zone. */
export function formatMoment(moment: string): string {
	return new Date(moment).toLocaleString(LOCALE, { dateStyle: 'medium', timeStyle: 'short' });
}

/** "Dec 24, 3:05 PM" this year and "Dec 24, 2025, 3:05 PM" otherwise. */
export function formatRecentMoment(moment: string): string {
	const time = new Date(moment).toLocaleTimeString(LOCALE, { timeStyle: 'short' });
	return `${formatRecentDate(moment)}, ${time}`;
}

/** "A", "A and B", or "A, B, and C". */
export function formatList(items: string[]): string {
	return new Intl.ListFormat(LOCALE).format(items);
}
