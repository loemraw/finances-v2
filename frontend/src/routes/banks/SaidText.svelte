<script lang="ts">
	import type { Said } from './data';

	let { said }: { said: Said } = $props();

	const parts = $derived.by(() => {
		let rest = said.text;
		const found: { text: string; href?: string }[] = [];
		for (const link of said.links ?? []) {
			const start = rest.indexOf(link.text);
			found.push({ text: rest.slice(0, start) }, link);
			rest = rest.slice(start + link.text.length);
		}
		return [...found, { text: rest }];
	});
</script>

{#each parts as { text, href }, index (index)}{#if href}<a class="ui-text-link" {href}>{text}</a
		>{:else}{text}{/if}{/each}
