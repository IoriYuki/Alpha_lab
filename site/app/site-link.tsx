import type {ComponentPropsWithoutRef} from 'react';

// The pinned Vinext build throws in next/link's navigateClientSide handler.
// Let the browser load the destination, including after hydration.
type SiteLinkProps = ComponentPropsWithoutRef<'a'> & {href: `/${string}`};

export default function SiteLink(props: SiteLinkProps) {
  return <a {...props}/>;
}
