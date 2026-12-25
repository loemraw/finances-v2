<script lang="ts">
	import type { Snippet } from 'svelte';
	import { page } from '$app/state';
	import { placeName, upFrom } from '$lib/navigation';

	interface Props {
		title: string;
		lead?: string;
		/** The name of what is one level up, if the page has loaded it. */
		upName?: string;
		/** Shown instead of the page at this address, so there is no link one level up. */
		standalone?: boolean;
		actions?: Snippet;
		class?: string;
	}

	let { title, lead, upName, standalone = false, actions, class: className }: Props = $props();

	const up = $derived(standalone ? null : upFrom(page.url.pathname));
	const classes = $derived(className ? `ui-page-header ${className}` : 'ui-page-header');
</script>

{#if up}
	<p class="ui-page-back" data-ui="page-back">
		<a href={up}>{upName ?? placeName(up)}</a>
	</p>
{/if}
<div class={classes} data-ui="page-header">
	<div class="ui-page-header__body" data-ui="page-header-body">
		<h1 class="ui-page-header__title" data-ui="page-header-title" tabindex="-1">{title}</h1>
		{#if lead}
			<p class="ui-page-header__lead" data-ui="page-header-lead">{lead}</p>
		{/if}
	</div>
	{#if actions}
		<div class="ui-page-header__actions" data-ui="page-header-actions">
			{@render actions()}
		</div>
	{/if}
</div>
