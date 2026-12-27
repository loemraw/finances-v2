<script lang="ts">
	import { sankey, sankeyLinkHorizontal } from 'd3-sankey';
	import { figureAddress } from '$lib/navigation';
	import { amountOf, fullName, type Flow, type FlowNode } from './data';

	let { flow, main, label }: { flow: Flow; main: string; label: string } = $props();

	/** So that the names of two thin ones in a column don't touch. */
	const GAP = 18;
	const ROW = 30;
	const THICK = 10;
	/** Narrower than this, a flow needs more color to be seen. */
	const THIN = 6;
	/** About what the letters of a text take. Whatever isn't here is as wide as a digit. */
	const NARROW = { width: 3.8, letters: /[ .,:;'()|/ijltfrI-]/g };
	const WIDE = { width: 10.5, letters: /[mwA-HJ-Z&…]/g };
	const DIGIT = 7.3;

	const id = $props.id();
	let width = $state(0);
	/** What someone points at, or has got to with the keyboard. */
	let reached = $state<string | null>(null);

	interface Drawn {
		id: string;
		node: FlowNode;
		value: number;
	}
	interface Joined {
		source: string;
		target: string;
		value: number;
	}

	/** Until the page is laid out, any width will do. */
	const across = $derived(width || 960);
	const side = $derived(Math.min(Math.max(across * 0.19, 120), 220));
	const height = $derived(
		Math.max(
			260,
			...[0, 1, 2, 3].map((column) => flow.nodes.filter((n) => n.column === column).length * ROW)
		)
	);

	/** The amounts become floats only for their place in the drawing. */
	const drawn = $derived(
		sankey<Drawn, Joined>()
			.nodeId((node) => node.id)
			.nodeAlign(({ node }) => node.column)
			.nodeSort(null)
			.linkSort(null)
			.nodeWidth(THICK)
			.nodePadding(GAP)
			.extent([
				[side, 8],
				[across - side, height - 8]
			])({
			nodes: flow.nodes.map((node) => ({ id: node.id, node, value: Number(node.value) })),
			links: flow.links.map((link) => ({ ...link, value: Number(link.value) }))
		})
	);
	const draw = sankeyLinkHorizontal<Drawn, Joined>();

	/** What flows through it: all that comes to it and goes on from it. */
	const lit = $derived(
		reached === null
			? []
			: [...follow(reached, 'source', 'target'), ...follow(reached, 'target', 'source')]
	);

	function follow(start: string, from: 'source' | 'target', to: 'source' | 'target'): string[] {
		const next = flow.links.filter((link) => link[from] === start).map((link) => link[to]);
		return [start, ...next.flatMap((id) => follow(id, from, to))];
	}

	const idOf = (end: string | number | { id: string }) =>
		typeof end === 'object' ? end.id : `${end}`;

	/** About how wide a text is. */
	function measure(text: string): number {
		const count = ({ letters }: { letters: RegExp }) => text.match(letters)?.length ?? 0;
		const [narrow, wide] = [count(NARROW), count(WIDE)];
		return narrow * NARROW.width + wide * WIDE.width + (text.length - narrow - wide) * DIGIT;
	}

	/** As much of the name as fits next to the amount, which is always there. */
	function shorten(node: FlowNode): string {
		const isAtSide = node.column === 0 || node.column === 3;
		const space = isAtSide ? side : (across - 2 * side) / 3 - THICK;
		const left = space - 17 - measure(amountOf(node, flow, main));
		let name = node.label;
		for (let letters = name.length - 1; letters > 0 && measure(name) > left; letters--) {
			name = `${node.label.slice(0, letters).trimEnd()}…`;
		}
		return name;
	}
</script>

{#snippet shape(node: (typeof drawn)['nodes'][number])}
	{@const { x0 = 0, x1 = 0, y0 = 0, y1 = 0 } = node}
	{@const isFirst = node.node.column === 0}
	<rect
		class="ui-flow__node"
		x={x0}
		y={y0}
		width={x1 - x0}
		height={Math.max(y1 - y0, 1)}
		data-lit={lit.includes(node.id) ? '' : undefined}
	/>
	<!-- The outline is a copy under the name, so that it doesn't cut into the line under it. -->
	<use class="ui-flow__outline" href="#{id}-{node.index}" />
	<text
		id="{id}-{node.index}"
		class="ui-flow__name"
		x={isFirst ? x0 - 6 : x1 + 6}
		y={(y0 + y1) / 2}
		dy="0.35em"
		text-anchor={isFirst ? 'end' : 'start'}
		><tspan class="ui-flow__label">{shorten(node.node)}</tspan><tspan class="ui-flow__amount" dx="6"
			>{amountOf(node.node, flow, main)}</tspan
		></text
	>
{/snippet}

<div class="ui-flow__diagram" bind:clientWidth={width}>
	<svg viewBox="0 0 {across} {height}" {height} role="group" aria-label={label}>
		{#each drawn.links as link, index (index)}
			{@const [source, target] = [idOf(link.source), idOf(link.target)]}
			<path
				class="ui-flow__link"
				d={draw(link)}
				stroke-width={Math.max(link.width ?? 0, 1.5)}
				data-thin={(link.width ?? 0) < THIN ? '' : undefined}
				role="presentation"
				data-lit={lit.includes(source) && lit.includes(target) ? '' : undefined}
				onpointerenter={() => (reached = target === 'in' ? source : target)}
				onpointerleave={() => (reached = null)}
			/>
		{/each}
		{#each drawn.nodes as node (node.id)}
			{@const { label: name, query } = node.node}
			{@const title = shorten(node.node) === name ? null : name}
			{#if query === null}
				<g
					role="presentation"
					onpointerenter={() => (reached = node.id)}
					onpointerleave={() => (reached = null)}
					>{#if title}<title>{title}</title>{/if}{@render shape(node)}</g
				>
			{:else}
				<a
					href={figureAddress(query, fullName(node.node, flow))}
					aria-label="{name}, {amountOf(node.node, flow, main)}"
					onpointerenter={() => (reached = node.id)}
					onpointerleave={() => (reached = null)}
					onfocus={() => (reached = node.id)}
					onblur={() => (reached = null)}
					>{#if title}<title>{title}</title>{/if}{@render shape(node)}</a
				>
			{/if}
		{/each}
	</svg>
</div>
