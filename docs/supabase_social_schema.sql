-- ============================================================================
-- FlowLocal Social, Account & Note Sharing Schema (Supabase / PostgreSQL)
-- Eseguire questo script nell'SQL Editor del proprio progetto Supabase.
-- Tutte le istruzioni sono idempotenti (ripetibili senza errori).
-- ============================================================================

-- 1. PROFILI UTENTE (@username univoco + profilo pubblico base)
create table if not exists public.profiles (
    id uuid primary key references auth.users (id) on delete cascade,
    username text not null unique,
    display_name text not null default '',
    avatar_color text not null default '#38BDF8',
    bio text not null default '',
    updated_at timestamptz not null default now(),
    constraint profiles_username_format check (username ~ '^[a-z0-9_.-]{3,32}$')
);

create index if not exists idx_profiles_username_lower
    on public.profiles (lower(username));

alter table public.profiles enable row level security;

drop policy if exists "Profiles readable by authenticated users" on public.profiles;
create policy "Profiles readable by authenticated users"
    on public.profiles for select
    to authenticated
    using (true);

drop policy if exists "Users insert own profile" on public.profiles;
create policy "Users insert own profile"
    on public.profiles for insert
    to authenticated
    with check (auth.uid() = id);

drop policy if exists "Users update own profile" on public.profiles;
create policy "Users update own profile"
    on public.profiles for update
    to authenticated
    using (auth.uid() = id)
    with check (auth.uid() = id);


-- 2. AMICIZIE & RICHIESTE DI AMICIZIA
create table if not exists public.friendships (
    id uuid primary key default gen_random_uuid(),
    requester_id uuid not null references public.profiles (id) on delete cascade,
    addressee_id uuid not null references public.profiles (id) on delete cascade,
    status text not null default 'pending' check (status in ('pending', 'accepted', 'declined')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint friendships_no_self check (requester_id <> addressee_id)
);

create unique index if not exists idx_friendships_pair
    on public.friendships (least(requester_id, addressee_id), greatest(requester_id, addressee_id));

create index if not exists idx_friendships_participants
    on public.friendships (requester_id, addressee_id, status);

alter table public.friendships enable row level security;

drop policy if exists "Participants view friendships" on public.friendships;
create policy "Participants view friendships"
    on public.friendships for select
    to authenticated
    using (auth.uid() = requester_id or auth.uid() = addressee_id);

drop policy if exists "Requester sends friend request" on public.friendships;
create policy "Requester sends friend request"
    on public.friendships for insert
    to authenticated
    with check (auth.uid() = requester_id and status = 'pending');

drop policy if exists "Addressee updates friendship status" on public.friendships;
create policy "Addressee updates friendship status"
    on public.friendships for update
    to authenticated
    using (auth.uid() = addressee_id or auth.uid() = requester_id)
    with check (auth.uid() = addressee_id or auth.uid() = requester_id);

drop policy if exists "Participants delete friendship" on public.friendships;
create policy "Participants delete friendship"
    on public.friendships for delete
    to authenticated
    using (auth.uid() = requester_id or auth.uid() = addressee_id);


-- 3. NOTE CONDIVISE (INBOX & INVIATE CON FORMATTAZIONE E MEDIA)
create table if not exists public.shared_notes (
    id uuid primary key default gen_random_uuid(),
    sender_id uuid not null references public.profiles (id) on delete cascade,
    recipient_id uuid not null references public.profiles (id) on delete cascade,
    note_title text not null default 'Nota condivisa',
    subject text not null default 'Generale',
    topic text not null default 'Generale',
    note_type text not null default 'appunto',
    message text not null default '',
    preview_text text not null default '',
    media_count integer not null default 0,
    attachment_count integer not null default 0,
    bundle_storage_path text not null default '',
    bundle_b64 text not null default '',
    is_read boolean not null default false,
    imported_locally boolean not null default false,
    created_at timestamptz not null default now()
);

create index if not exists idx_shared_notes_recipient
    on public.shared_notes (recipient_id, created_at desc);

create index if not exists idx_shared_notes_sender
    on public.shared_notes (sender_id, created_at desc);

alter table public.shared_notes enable row level security;

drop policy if exists "Sender and recipient read shared notes" on public.shared_notes;
create policy "Sender and recipient read shared notes"
    on public.shared_notes for select
    to authenticated
    using (auth.uid() = sender_id or auth.uid() = recipient_id);

drop policy if exists "Authenticated user sends shared notes to accepted friends" on public.shared_notes;
create policy "Authenticated user sends shared notes to accepted friends"
    on public.shared_notes for insert
    to authenticated
    with check (
        auth.uid() = sender_id
        and exists (
            select 1 from public.friendships f
            where f.status = 'accepted'
              and (
                  (f.requester_id = sender_id and f.addressee_id = recipient_id)
                  or
                  (f.requester_id = recipient_id and f.addressee_id = sender_id)
              )
        )
    );

drop policy if exists "Recipient updates read or imported status" on public.shared_notes;
create policy "Recipient updates read or imported status"
    on public.shared_notes for update
    to authenticated
    using (auth.uid() = recipient_id)
    with check (auth.uid() = recipient_id);

drop policy if exists "Sender or recipient deletes shared note" on public.shared_notes;
create policy "Sender or recipient deletes shared note"
    on public.shared_notes for delete
    to authenticated
    using (auth.uid() = sender_id or auth.uid() = recipient_id);


-- 4. STORAGE BUCKET PER PACCHETTI .flownote (MEDIA E ALLEGATI)
insert into storage.buckets (id, name, public)
values ('note-bundles', 'note-bundles', false)
on conflict (id) do nothing;

drop policy if exists "Authenticated upload note bundles" on storage.objects;
create policy "Authenticated upload note bundles"
    on storage.objects for insert
    to authenticated
    with check (bucket_id = 'note-bundles');

drop policy if exists "Authenticated read note bundles" on storage.objects;
create policy "Authenticated read note bundles"
    on storage.objects for select
    to authenticated
    using (bucket_id = 'note-bundles');

drop policy if exists "Owner delete note bundles" on storage.objects;
create policy "Owner delete note bundles"
    on storage.objects for delete
    to authenticated
    using (bucket_id = 'note-bundles' and owner = auth.uid());

-- 5. PERMESSI ESPLICITI POSTGREST (NECESSARI CON CHIAVI PUBLISHABLE / NUOVI PROGETTI)
grant usage on schema public to anon, authenticated;
grant select, insert, update, delete on table public.profiles to authenticated;
grant select, insert, update, delete on table public.friendships to authenticated;
grant select, insert, update, delete on table public.shared_notes to authenticated;

-- 6. TRIGGER AUTOMATICO PROFILO ALLA REGISTRAZIONE
create or replace function public.handle_new_flowlocal_user()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
declare
    v_uname text;
    v_disp text;
begin
    v_uname := lower(regexp_replace(coalesce(new.raw_user_meta_data->>'username', split_part(coalesce(new.email, ''), '@', 1), ''), '[^a-z0-9_.-]+', '', 'g'));
    if length(v_uname) < 3 then
        v_uname := 'user_' || substr(replace(new.id::text, '-', ''), 1, 8);
    end if;
    v_uname := substr(v_uname, 1, 32);
    v_disp := coalesce(nullif(trim(new.raw_user_meta_data->>'display_name'), ''), v_uname);

    insert into public.profiles (id, username, display_name, avatar_color)
    values (new.id, v_uname, v_disp, '#38BDF8')
    on conflict (id) do nothing;
    return new;
exception when others then
    return new;
end;
$$;

drop trigger if exists on_auth_user_created_flowlocal on auth.users;
create trigger on_auth_user_created_flowlocal
    after insert on auth.users
    for each row execute procedure public.handle_new_flowlocal_user();
