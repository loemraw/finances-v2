<script lang="ts">
	import { scaleLinear } from 'd3-scale';
	import { line } from 'd3-shape';
	import { addDays } from '$lib/days';
	import { formatMoney, formatRecentDate } from '$lib/format';
	import { changesAddress } from '$lib/navigation';
	import type { Day } from './data';

	interface Props {
		/** Whose worth it is. */
		name: string;
		/** The latest first. */
		days: Day[];
		main: string;
		/** The period that's looked at, which stands out. */
		since: string;
		until: string;
		of: string | null;
	}

	let { name, days, main, since, until, of }: Props = $props();

	const HEIGHT = 200;
	const TOP = 20;
	const BOTTOM = 26;
	/** What stays free at both ends, and about what a digit takes. */
	const EDGE = 8;
	const DIGIT = 7.5;
	const TICKS = 3;

	const id = $props.id();
	let width = $state(0);
	/** The day under the pointer. */
	let reached = $state<number | null>(null);

	interface Point {
		index: number;
		date: string;
		/** Exact, for its text. */
		amount: string;
		/** Only for its place in the drawing. */
		value: number;
	}

	const dates = $derived(days.map((day) => day.date).reverse());
	const points = $derived(
		[...days]
			.reverse()
			.flatMap(({ date, end }, index): Point[] =>
				end.value === null ? [] : [{ index, date, amount: end.value, value: Number(end.value) }]
			)
	);
	const lowest = $derived(
		points.reduce<Point | null>((a, b) => (a && a.value <= b.value ? a : b), null)
	);
	const highest = $derived(
		points.reduce<Point | null>((a, b) => (a && a.value >= b.value ? a : b), null)
	);

	/** Until the page is laid out, any width will do. */
	const across = $derived(width || 640);
	const y = $derived.by(() => {
		const [low, high] = [lowest?.value ?? 0, highest?.value ?? 0];
		const domain = low === high ? [low - 1, high + 1] : [low, high];
		return scaleLinear(domain, [HEIGHT - BOTTOM - EDGE, TOP]).nice(TICKS);
	});
	const ticks = $derived(y.ticks(TICKS));
	/** The amounts stand left of the line, so that it never crosses them. */
	const left = $derived(2 * EDGE + Math.max(...ticks.map((tick) => label(tick).length), 0) * DIGIT);
	const x = $derived(scaleLinear([0, Math.max(dates.length - 1, 1)], [left, across - EDGE]));
	const draw = $derived(
		line<{ index: number; value: number | null }>()
			.defined(({ value }) => value !== null)
			.x(({ index }) => x(index))
			.y(({ value }) => y(value ?? 0))
	);
	const all = $derived(
		dates.map((date, index) => ({
			index,
			value: points.find((point) => point.date === date)?.value ?? null
		}))
	);
	const from = $derived(Math.max(dates.indexOf(since), 0));
	const to = $derived(dates.indexOf(until));
	const at = $derived(reached === null ? null : (points.find((p) => p.index === reached) ?? null));

	const say = (point: Point) =>
		`${formatMoney(point.amount, main)} on ${formatRecentDate(point.date)}`;
	const description = $derived.by(() => {
		const [first, last] = [points[0], points.at(-1)];
		return first && last && highest && lowest
			? `First ${say(first)}, last ${say(last)}, highest ${say(highest)}, lowest ${say(lowest)}`
			: 'Nothing in it has a price';
	});
	const title = $derived(
		`${name} from ${formatRecentDate(dates[0] ?? since)} to ${formatRecentDate(dates.at(-1) ?? until)}`
	);

	/** An amount at a line across, with decimals only if the lines are that close. */
	function label(tick: number): string {
		const text = formatMoney(String(tick), main);
		return Number.isInteger(tick) ? text.replace(/\.0+(?!\d)/, '') : text;
	}

	/** Everything from halfway after the day before to halfway before the next one. */
	const step = $derived((across - EDGE - left) / Math.max(dates.length - 1, 1));

	function nameOf(day: Day): string {
		const value = day.end.value === null ? 'no price' : formatMoney(day.end.value, main);
		return `${formatRecentDate(day.date)}, ${value}`;
	}
</script>

<div class="ui-line">
	<div class="ui-line__plot" bind:clientWidth={width}>
		<svg
			class="ui-line__drawing"
			viewBox="0 0 {across} {HEIGHT}"
			height={HEIGHT}
			role="group"
			aria-label={title}
			aria-describedby="{id}-description"
		>
			<desc id="{id}-description">{description}</desc>
			{#if to > from}
				<rect
					class="ui-line__period"
					x={x(from)}
					width={x(to) - x(from)}
					y="0"
					height={HEIGHT - BOTTOM}
				/>
			{/if}
			{#each ticks as tick (tick)}
				<line class="ui-line__rule" x1={left} x2={across} y1={y(tick)} y2={y(tick)} />
				<text class="ui-line__label" x={EDGE} y={y(tick)} dy="0.35em">{label(tick)}</text>
			{/each}
			<text class="ui-line__label" x={x(0)} y={HEIGHT - EDGE}>
				{formatRecentDate(dates[0] ?? since)}
			</text>
			<text class="ui-line__label" x={across - EDGE} y={HEIGHT - EDGE} text-anchor="end">
				{formatRecentDate(dates.at(-1) ?? until)}
			</text>
			<path class="ui-line__path" d={draw(all)} />
			{#if to > from}
				<path class="ui-line__path" data-period d={draw(all.slice(from, to + 1))} />
			{/if}
			{#if at}
				<line
					class="ui-line__pointer"
					x1={x(at.index)}
					x2={x(at.index)}
					y1="0"
					y2={HEIGHT - BOTTOM}
				/>
				<circle class="ui-line__point" cx={x(at.index)} cy={y(at.value)} r="4" />
			{/if}
			<!-- Not stops for the Tab key, because there can be hundreds. The table has the same links. -->
			{#each days as day, back (day.date)}
				{@const index = days.length - 1 - back}
				<a
					href={changesAddress({ since: addDays(day.date, -1), until: day.date, of })}
					aria-label={nameOf(day)}
					tabindex="-1"
					data-sveltekit-noscroll
					onpointerenter={() => (reached = index)}
					onpointerleave={() => (reached = null)}
				>
					<rect class="ui-line__day" x={x(index) - step / 2} width={step} y="0" height={HEIGHT} />
				</a>
			{/each}
		</svg>
	</div>
	<p class="ui-line__said">
		{#if at}
			{formatRecentDate(at.date)}:
			<span class="ui-amount">{formatMoney(at.amount, main)}</span>
		{:else if highest && lowest}
			Highest <span class="ui-amount">{formatMoney(highest.amount, main)}</span> on
			{formatRecentDate(highest.date)}, lowest
			<span class="ui-amount">{formatMoney(lowest.amount, main)}</span> on
			{formatRecentDate(lowest.date)}
		{/if}
	</p>
</div>
