<script lang="ts">
	import { scaleLinear } from 'd3-scale';
	import { curveStepAfter, line } from 'd3-shape';
	import type { Schemas } from '$lib/api/client';
	import { formatMoney } from '$lib/format';

	let { days, main }: { days: Schemas['SpendingDayOut'][]; main: string } = $props();

	const HEIGHT = 170;
	const EDGE = 10;
	const BASE = HEIGHT - 28;
	const id = $props.id();
	let width = $state(0);
	const across = $derived(width || 640);
	const actuals = $derived(days.flatMap(({ spent }) => (spent === null ? [] : [spent])));
	const last = $derived(actuals.length);
	const end = $derived(days.length);
	const budget = $derived(days.at(-1)?.pace ?? '0');

	// Only positions in the drawing use floats. Read both amounts from the selected day.
	const points = $derived([0, ...actuals.map(Number)]);
	const y = $derived.by(() => {
		const low = Math.min(...points);
		const high = Math.max(...points, Number(budget));
		return scaleLinear([low, low === high ? 1 : high], [BASE, EDGE + 4]).nice(3);
	});
	const ticks = $derived(y.ticks(3));
	function label(value: number) {
		return formatMoney(String(value), main).replace(/\.0+(?!\d)/, '');
	}
	const left = $derived(EDGE * 2 + Math.max(...ticks.map((t) => label(t).length)) * 7.5);
	const x = $derived(scaleLinear([0, end], [left, across - EDGE]));
	const step = $derived(
		line<number>()
			.x((_, index) => x(index))
			.y((value) => y(value))
			.curve(curveStepAfter)
	);
	const dates = $derived(across - left > 450 ? [1, 8, 15, 22, end] : [1, 15, end]);
	function date(day: number) {
		return new Date(`${days[day - 1]?.date}T00:00:00`).toLocaleDateString('en-US', {
			month: 'short',
			day: 'numeric'
		});
	}

	let selected = $state<number | null>(null);
	const day = $derived(Math.min(selected ?? last, last));
	const spent = $derived(formatMoney(actuals[day - 1] ?? '0', main));
	const pace = $derived(formatMoney(days[day - 1]?.pace ?? '0', main));

	function choose(index: number) {
		selected = Math.max(1, Math.min(last, index));
	}

	function inspect(event: PointerEvent & { currentTarget: HTMLDivElement }) {
		const plot = event.currentTarget;
		if (event.type === 'pointerdown') plot.setPointerCapture?.(event.pointerId);
		choose(Math.round(x.invert(event.clientX - plot.getBoundingClientRect().left)));
	}

	function move(event: KeyboardEvent) {
		switch (event.key) {
			case 'Home':
				choose(1);
				break;
			case 'End':
				choose(last);
				break;
			case 'ArrowLeft':
			case 'ArrowDown':
				choose(day - 1);
				break;
			case 'ArrowRight':
			case 'ArrowUp':
				choose(day + 1);
				break;
			default:
				return;
		}
		event.preventDefault();
	}
</script>

<div class="ui-line">
	<div
		class="ui-line__plot ui-spending"
		role="slider"
		tabindex="0"
		aria-label="Spending by day"
		aria-valuemin="1"
		aria-valuemax={last}
		aria-valuenow={day}
		aria-valuetext="{date(day)} · Spent {spent} · Even pace {pace}"
		aria-describedby="{id}-pace"
		bind:clientWidth={width}
		onpointerdown={inspect}
		onpointermove={inspect}
		onkeydown={move}
	>
		<svg
			class="ui-line__drawing"
			viewBox="0 0 {across} {HEIGHT}"
			height={HEIGHT}
			aria-hidden="true"
		>
			{#each ticks as tick (tick)}
				<line class="ui-line__rule" x1={left} x2={across - EDGE} y1={y(tick)} y2={y(tick)} />
				<text class="ui-line__label" x={EDGE} y={y(tick)} dy="0.35em">{label(tick)}</text>
			{/each}
			{#each dates as index (index)}
				<text
					class="ui-line__label"
					x={x(index)}
					y={HEIGHT - EDGE}
					text-anchor={index === end ? 'end' : index === 1 ? 'start' : 'middle'}>{date(index)}</text
				>
			{/each}
			<path class="ui-line__path" data-period d={step(points)} />
			<line
				class="ui-line__path"
				stroke-dasharray="6 4"
				x1={left}
				y1={y(0)}
				x2={x(end)}
				y2={y(Number(budget))}
			/>
			<line class="ui-line__pointer" x1={x(day)} x2={x(day)} y1={EDGE} y2={BASE} />
			<circle class="ui-line__point" cx={x(day)} cy={y(points[day] ?? 0)} r="4" />
		</svg>
	</div>
	<p class="ui-spending__readout">
		<strong>{date(day)}</strong>
		<span>· <span class="ui-spending__key">Spent</span> <span class="ui-amount">{spent}</span></span
		>
		<span
			>· <span class="ui-spending__key" data-pace>Even pace</span>
			<span class="ui-amount">{pace}</span></span
		>
	</p>
	<p class="ui-line__said" id="{id}-pace">
		Even pace spreads the full budget equally across {end} days.
	</p>
</div>
