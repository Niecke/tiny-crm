import { useMutation, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate } from '@tanstack/react-router'
import type { ProfileCreate } from '../../../api/types'
import { ProfileForm } from '../../../components/ProfileForm'
import { createProfile, invalidateProfiles, profileQuery } from '../../../profiles'

export const Route = createFileRoute('/_authed/profiles/new')({
  component: NewProfile,
})

function NewProfile() {
  const { api } = Route.useRouteContext()
  const filters = Route.useSearch()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: (body: ProfileCreate) => createProfile(api, body),
    onSuccess: async (profile) => {
      queryClient.setQueryData(profileQuery(api, profile.id).queryKey, profile)
      await invalidateProfiles(queryClient)
      await navigate({ to: '/profiles/$profileId', params: { profileId: profile.id }, search: filters, replace: true })
    },
  })

  return (
    <div className="page page-narrow">
      <Link to="/profiles" search={filters} className="back-link">
        ← Profiles
      </Link>
      <header className="page-header">
        <h1>New profile</h1>
        <p>A recurring "Review profile" task is created with it, on the cadence below.</p>
      </header>
      <ProfileForm
        onSubmit={(body) => mutation.mutate(body)}
        submitLabel="Add profile"
        pending={mutation.isPending}
        error={mutation.error}
        cancel={
          <Link to="/profiles" search={filters} className="button button-quiet">
            Cancel
          </Link>
        }
      />
    </div>
  )
}
