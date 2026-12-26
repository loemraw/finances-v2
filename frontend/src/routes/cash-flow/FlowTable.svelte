<script lang="ts">
	import { formatMoney } from '$lib/format';
	import { figureAddress } from '$lib/navigation';
	import { Table } from '$lib/ui';
	import { size } from '../budgets/data';
	import { fullName, type Flow, type FlowNode } from './data';

	let { flow, main }: { flow: Flow; main: string } = $props();

	const inColumn = (column: number) => flow.nodes.filter((node) => node.column === column);
	const sources = $derived(inColumn(0).filter((node) => node.query !== null));
	const groups = $derived(inColumn(2).filter((node) => node.query !== null));
	const rest = $derived(flow.nodes.filter(({ id }) => id === 'left' || id === 'before'));

	function partsOf(group: FlowNode): FlowNode[] {
		const targets = flow.links.filter((link) => link.source === group.id).map((l) => l.target);
		return flow.nodes.filter((node) => targets.includes(node.id));
	}
</script>

{#snippet heading(label: string, value: string)}
	<tr class="ui-table__group">
		<th scope="rowgroup" data-fold="main">{label}</th>
		<td class="ui-table__number" data-fold="figure">{formatMoney(value, main)}</td>
	</tr>
{/snippet}

{#snippet row(node: FlowNode, isPart = false, hasParts = false)}
	<tr class={isPart ? 'ui-table__part' : undefined} data-has-parts={hasParts ? '' : undefined}>
		<th scope="row" data-fold="main">
			<a
				href={figureAddress(node.query ?? '', fullName(node, flow))}
				data-short={node.label.length <= 10 ? 'true' : undefined}>{node.label}</a
			>
		</th>
		<td class="ui-table__number" data-fold="figure">{formatMoney(node.value, main)}</td>
	</tr>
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
			{@render heading('Money in', flow.in.value ?? '0')}
			{#each sources as node (node.id)}{@render row(node)}{/each}
		</tbody>
	{/if}
	{#if groups.length > 0}
		<tbody>
			{@render heading('Money out', size(flow.out.value ?? '0'))}
			{#each groups as group (group.id)}
				{@const parts = partsOf(group)}
				{@render row(group, false, parts.length > 0)}
				{#each parts as part (part.id)}{@render row(part, true)}{/each}
			{/each}
		</tbody>
	{/if}
	{#each rest as node (node.id)}
		<tbody>{@render heading(node.label, node.value)}</tbody>
	{/each}
</Table>
