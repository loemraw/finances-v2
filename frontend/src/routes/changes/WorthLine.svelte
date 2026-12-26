<script lang="ts">
	import { scaleLinear } from 'd3-scale';
	import { line } from 'd3-shape';
	import { addDays } from '$lib/days';
	import { formatMoney, formatRecentDate } from '$lib/format';
	import { changesAddress } from '$lib/navigation';
	import type { Day } from './data';

	interface Props {
		/** What the line is of. */
		name: string;
		/** The latest first. */
		days: Day[];
		main: string;
		/** The period that's looked at, which stands out. */
		since: string;
		until: string;
		of: string | null;
		onchoose: (asked: { since: string; until: string }) => void;
	}

	let { name, days, main, since, until, of, onchoose }: Props = $props();

	const HEIGHT = 200;
	const TOP = 20;
	const BOTTOM = 6;
	const TICKS = 3;

	const id = $props.id();
	let width = $state(0);
	/** The day under the pointer, or the one that the keyboard has got to. */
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
	const x = $derived(scaleLinear([0, Math.max(dates.length - 1, 1)], [1, across - 1]));
	const y = $derived.by(() => {
		const [low, high] = [lowest?.value ?? 0, highest?.value ?? 0];
		const domain = low === high ? [low - 1, high + 1] : [low, high];
		return scaleLinear(domain, [HEIGHT - BOTTOM, TOP]).nice(TICKS);
	});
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

	/** The period that ends on a day, if that's the only one in it. */
	function dayAt(index: number): { since: string; until: string } | null {
		const day = dates[index];
		return day === undefined ? null : { since: addDays(day, -1), until: day };
	}

	function indexAt(event: MouseEvent & { currentTarget: HTMLElement }): number {
		const box = event.currentTarget.getBoundingClientRect();
		const index = Math.round(x.invert(event.clientX - box.left));
		return Math.min(Math.max(index, 0), dates.length - 1);
	}

	function choose(index: number) {
		const day = dayAt(index);
		if (day) {
			onchoose(day);
		}
	}

	function press(event: KeyboardEvent) {
		if (event.key === 'Enter') {
			choose(reached ?? to);
		} else if (event.key === 'Escape') {
			reached = null;
		}
	}
</script>

<div class="ui-line" data-stay>
	<div class="ui-line__plot" bind:clientWidth={width}>
		<svg
			class="ui-line__drawing"
			viewBox="0 0 {across} {HEIGHT}"
			height={HEIGHT}
			role="img"
			aria-label={title}
			aria-describedby="{id}-description"
		>
			<desc id="{id}-description">{description}</desc>
			{#if to > from}
				<rect class="ui-line__period" x={x(from)} width={x(to) - x(from)} y="0" height={HEIGHT} />
			{/if}
			{#each y.ticks(TICKS) as tick (tick)}
				<line class="ui-line__rule" x1="0" x2={across} y1={y(tick)} y2={y(tick)} />
				<text class="ui-line__label" x="0" y={y(tick) - 4}>{label(tick)}</text>
			{/each}
			<path class="ui-line__path" d={draw(all)} />
			{#if to > from}
				<path class="ui-line__path" data-period d={draw(all.slice(from, to + 1))} />
			{/if}
			{#if at}
				<line class="ui-line__pointer" x1={x(at.index)} x2={x(at.index)} y1="0" y2={HEIGHT} />
				<circle class="ui-line__point" cx={x(at.index)} cy={y(at.value)} r="4" />
			{/if}
		</svg>
		<!-- One stop for the keyboard, where the arrow keys go from day to day. -->
		<input
			type="range"
			class="ui-line__days"
			aria-label="Day"
			aria-valuetext={at
				? `${formatRecentDate(at.date)}, ${formatMoney(at.amount, main)}`
				: formatRecentDate(dates[reached ?? to] ?? until)}
			min="0"
			max={dates.length - 1}
			value={reached ?? to}
			oninput={(event) => (reached = event.currentTarget.valueAsNumber)}
			onpointermove={(event) => (reached = indexAt(event))}
			onpointerleave={(event) => event.pointerType === 'mouse' && (reached = null)}
			onclick={(event) => choose(indexAt(event))}
			onkeydown={press}
		/>
	</div>
	<div class="ui-line__ends">
		<span>{formatRecentDate(dates[0] ?? since)}</span>
		<span>{formatRecentDate(dates.at(-1) ?? until)}</span>
	</div>
	<p class="ui-line__said">
		{#if at}
			{@const day = dayAt(at.index)}
			{formatRecentDate(at.date)}: <span class="ui-amount">{formatMoney(at.amount, main)}</span>.
			{#if day}
				<a class="ui-inline-link" href={changesAddress({ ...day, of })}>What changed that day</a>
			{/if}
		{:else if highest && lowest}
			Highest <span class="ui-amount">{formatMoney(highest.amount, main)}</span> on
			{formatRecentDate(highest.date)}, lowest
			<span class="ui-amount">{formatMoney(lowest.amount, main)}</span> on
			{formatRecentDate(lowest.date)}
		{/if}
	</p>
</div>
