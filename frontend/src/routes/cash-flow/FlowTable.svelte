<script lang="ts">
	import { formatMoney } from '$lib/format';
	import { figureAddress } from '$lib/navigation';
	import { Table } from '$lib/ui';
	import { amountOf, fullName, partName, type Flow, type FlowNode } from './data';

	let { flow, main }: { flow: Flow; main: string } = $props();

	const inColumn = (column: number) => flow.nodes.filter((node) => node.column === column);
	const sources = $derived(inColumn(0).filter((node) => node.query !== null));
	const groups = $derived(inColumn(2).filter((node) => node.query !== null));
	const rest = $derived(flow.nodes.filter(({ id }) => id === 'left' || id === 'before'));

	function linesOf(group: FlowNode): FlowNode[] {
		const targets = flow.links.filter((link) => link.source === group.id).map((l) => l.target);
		return flow.nodes.filter((node) => targets.includes(node.id));
	}
</script>

{#snippet heading(label: string, amount: string)}
	<tr class="ui-table__group">
		<th scope="rowgroup" data-fold="main">{label}</th>
		<td class="ui-table__number" data-fold="figure">{amount}</td>
	</tr>
{/snippet}

{#snippet cells(label: string, name: string, query: string | null, amount: string)}
	<th scope="row" data-fold="main">
		<a href={figureAddress(query ?? '', name)} data-short={label.length <= 10 ? 'true' : undefined}
			>{label}</a
		>
	</th>
	<td class="ui-table__number" data-fold="figure">{amount}</td>
{/snippet}

{#snippet nodeCells(node: FlowNode)}
	{@render cells(node.label, fullName(node, flow), node.query, amountOf(node, flow, main))}
{/snippet}

<Table label="Where money came from and went" class="ui-table--flow">
	<thead>
		<tr>
			<th scope="col" data-fold="main">Where from or to</th>
			<th scope="col" class="ui-table__number" data-fold="figure">Amount</th>
		</tr>
	</thead>
	{#if sources.length > 0}
		<tbody>
			{@render heading('Money in', formatMoney(flow.in.value ?? '0', main))}
			{#each sources as node (node.id)}<tr>{@render nodeCells(node)}</tr>{/each}
		</tbody>
	{/if}
	{#if groups.length > 0}
		<tbody>
			{@render heading('Money out', formatMoney(flow.out.value ?? '0', main))}
			{#each groups as group (group.id)}
				{@const lines = linesOf(group)}
				<tr data-has-parts={lines.length > 0 ? '' : undefined}>{@render nodeCells(group)}</tr>
				{#each lines as line (line.id)}
					<tr class="ui-table__part">{@render nodeCells(line)}</tr>
					{#each line.parts as part (part.query)}
						<tr class="ui-table__part" data-deeper>
							{@render cells(
								part.label,
								partName(part, line, flow),
								part.query,
								formatMoney(`-${part.value}`, main)
							)}
						</tr>
					{/each}
				{/each}
			{/each}
		</tbody>
	{/if}
	{#each rest as node (node.id)}
		<tbody>{@render heading(node.label, amountOf(node, flow, main))}</tbody>
	{/each}
</Table>
