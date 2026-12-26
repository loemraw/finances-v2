<script lang="ts">
	import type { Asset } from '$lib/books/book';
	import { formatList } from '$lib/format';
	import { assetName } from '../accounts/data';

	/** Says what an amount leaves out, if anything. */
	let { missing, assets }: { missing: string[]; assets: Asset[] } = $props();
</script>

{#if missing.length > 0}
	Leaves out {formatList(missing.map((asset) => assetName(asset, assets)))}, because {missing.length ===
	1
		? 'it has'
		: 'they have'} no price.
{/if}
