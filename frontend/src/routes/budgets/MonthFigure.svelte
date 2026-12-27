<script lang="ts">
	import type { Asset } from '$lib/books/book';
	import { formatMoney } from '$lib/format';
	import { Figure } from '$lib/ui';
	import type { Total } from './data';
	import MissingPrices from './MissingPrices.svelte';

	interface Props {
		label: string;
		total: Total;
		main: string;
		assets: Asset[];
	}

	let { label, total, main, assets }: Props = $props();
</script>

{#snippet notes()}
	<p><MissingPrices missing={total.missing} {assets} /></p>
{/snippet}

<Figure
	{label}
	value={total.value === null ? 'No price' : formatMoney(total.value, main)}
	tone={total.value === null ? 'warning' : 'neutral'}
	children={total.missing.length > 0 ? notes : undefined}
/>
