import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate } from '@tanstack/react-router'
import type { ProfileCreate } from '../../../../api/types'
import { ProfileForm } from '../../../../components/ProfileForm'
import { StaleSaveNotice } from '../../../../components/StaleSaveNotice'
import { invalidateProfiles, profileQuery, updateProfile } from '../../../../profiles'
import { formError, useEditVersion } from '../../../../useEditVersion'

export const Route = createFileRoute('/_authed/profiles/$profileId/edit')({
  component: EditProfile,
})

function EditProfile() {
  const { api } = Route.useRouteContext()
  const { profileId } = Route.useParams()
  const filters = Route.useSearch()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const profile = useQuery(profileQuery(api, profileId))
  const editing = useEditVersion(profile)
  const mutation = useMutation({
    mutationFn: (body: ProfileCreate) => updateProfile(api, profileId, body, editing.version),
    onSuccess: async (saved) => {
      queryClient.setQueryData(profileQuery(api, profileId).queryKey, saved)
      await invalidateProfiles(queryClient)
      await navigate({ to: '/profiles/$profileId', params: { profileId }, search: filters, replace: true })
    },
  })

  return (
    <div className="page page-narrow">
      <Link to="/profiles/$profileId" params={{ profileId }} search={filters} className="back-link">
        ← {profile.data?.name ?? 'Profile'}
      </Link>
      <header className="page-header">
        <h1>Edit profile</h1>
      </header>
      <StaleSaveNotice error={mutation.error} onReload={() => void editing.reload().then(() => mutation.reset())} />
      {profile.isPending ? (
        <p className="muted">Loading…</p>
      ) : profile.error ? (
        <p className="form-error">{profile.error.message}</p>
      ) : (
        <ProfileForm
          key={editing.formKey}
          initial={profile.data}
          onSubmit={(body) => mutation.mutate(body)}
          submitLabel="Save changes"
          pending={mutation.isPending}
          error={formError(mutation.error)}
          cancel={
            <Link to="/profiles/$profileId" params={{ profileId }} search={filters} className="button button-quiet">
              Cancel
            </Link>
          }
        />
      )}
    </div>
  )
}
