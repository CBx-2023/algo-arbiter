#!/bin/bash
# Provision one local macOS host_restricted seat. The default is a printable plan.
set -euo pipefail
export LC_ALL=C
PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH

usage() {
    cat <<'EOF'
Usage: create_seat_user.sh [--operator NAME] [--seat NAME] [--group NAME]
                           [--uid NUMBER] [--gid NUMBER] [--apply]
Defaults: current login (sudo's originating user), labseat1, SEAT_grp, 55101, 55101.
Run first without --apply to review. Only the operator should execute --apply.
EOF
}
die() { printf 'Stopped: %s\n' "$*" >&2; exit 1; }

apply=0
operator=
seat=labseat1
seat_group=
seat_uid=55101
seat_gid=55101
while (($#)); do
    case $1 in
        --apply) apply=1 ;;
        --help|-h) usage; exit 0 ;;
        --operator|--seat|--group|--uid|--gid)
            (($# >= 2)) && [[ -n $2 ]] || die "$1 requires a value"
            case $1 in
                --operator) operator=$2 ;; --seat) seat=$2 ;; --group) seat_group=$2 ;;
                --uid) seat_uid=$2 ;; --gid) seat_gid=$2 ;;
            esac
            shift ;;
        *) die "unknown option $1" ;;
    esac
    shift
done

[[ $(/usr/bin/uname -s) == Darwin ]] || die "this provisioning plan is for macOS"
operator=${operator:-${SUDO_USER:-$(/usr/bin/id -un)}}
seat_group=${seat_group:-${seat}_grp}
for name in "$seat" "$seat_group"; do
    [[ $name =~ ^[a-z][a-z0-9_-]{0,30}$ ]] || die "invalid local record name"
done
[[ $operator =~ ^[A-Za-z][A-Za-z0-9._-]{0,63}$ ]] || die "invalid operator short name"
[[ $operator != root && $seat != "$operator" ]] || die "supply a distinct ordinary operator account"
for number in "$seat_uid" "$seat_gid"; do
    [[ $number =~ ^[1-9][0-9]{2,9}$ ]] && ((number >= 501 && number <= 2147483646)) ||
        die "seat UID and GID must be ordinary numeric IDs between 501 and 2147483646"
done
seat_home=/Users/$seat
sockets=/Users/Shared/sapper-lab-seats
workspaces=/Users/Shared/sapper-lab-workspaces
workspace=$workspaces/$seat
lock=/private/var/run/sapper-lab-seat-provision.lock
user_record=/Users/$seat

# Print the same argv that apply passes to sudo, using shell quoting (Bash 3.2).
privileged() {
    local why=$1
    shift
    printf '# %s\n' "$why"
    printf '%q' /usr/bin/sudo
    printf ' %q' "$@"
    printf '\n'
    if ((apply)); then /usr/bin/sudo "$@"; fi
}

unused_record() {
    local matches
    matches=$(/usr/bin/dscl /Search -search "$1" "$2" "$3") || die "Directory Service search failed ($1 $2)"
    [[ -z $matches ]] || die "$1 $2=$3 is already in use; inspect any partial prior run before proceeding"
}

no_acl() {
    local listing
    listing=$(/bin/ls -lde "$1") || die "unable to inspect ACL on $1"
    [[ $listing != *$'\n'* ]] || die "$1 carries an extended ACL; review its access entries"
}

check_parents() {
    local dir mode
    for dir in /Users /Users/Shared; do
        [[ -d $dir && ! -L $dir && $(/usr/bin/stat -f %u "$dir") == 0 ]] ||
            die "expected a root-owned real directory at $dir"
        mode=$(/usr/bin/stat -f %Op "$dir") # Full octal mode includes the sticky bit.
        if ((8#$mode & 022)); then
            [[ $dir == /Users/Shared ]] && ((8#$mode & 01000)) ||
                die "shared writable parent must have sticky-bit protection: $dir"
        fi
    done
}

printf '# macOS seat provision · %s\n' "$( ((apply)) && printf APPLY || printf 'PRINT ONLY')"
privileged 'Serialize local seat allocations; the lock is under the root-owned run directory.' \
    /bin/mkdir -m 0700 "$lock"
if ((apply)); then
    trap 'privileged "Release the root-owned allocation lock." /bin/rmdir "$lock"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    check_parents
    operator_uid=$(/usr/bin/id -u "$operator") || die "operator must already exist"
    [[ $operator_uid != 0 ]] || die "operator must be non-root"
    unused_record /Users RecordName "$seat"
    unused_record /Users UniqueID "$seat_uid"
    unused_record /Groups RecordName "$seat_group"
    unused_record /Groups PrimaryGroupID "$seat_gid"
    unused_record /Users PrimaryGroupID "$seat_gid"
    unused_record /Groups GroupMembership "$seat"
    [[ ! -e $seat_home && ! -L $seat_home ]] || die "seat HOME already exists: $seat_home"
    [[ ! -e $workspace && ! -L $workspace ]] || die "seat workspace already exists: $workspace"
fi

# More seats can share the same daemon-owned endpoint directory. Only adopt an
# existing directory with the exact expected attributes; never repair it in place.
if [[ -e $sockets || -L $sockets ]]; then
    [[ -d $sockets && ! -L $sockets ]] || die "socket directory path is already occupied"
    if ((apply)); then
        [[ $(/usr/bin/stat -f '%u:%Op' "$sockets") == "$operator_uid:40711" ]] ||
            die "existing socket directory requires the operator UID and mode 0711"
        no_acl "$sockets"
    fi
    printf '# Reuse %s after checking owner, mode 0711 and ACL.\n' "$sockets"
else
    privileged 'Create the shared endpoint directory exclusively under /Users/Shared.' /bin/mkdir -m 0711 "$sockets"
    privileged 'Remove inherited ACLs before handing the endpoint directory to the operator.' /bin/chmod -N "$sockets"
    privileged 'Let the unprivileged daemon create and clean up seat sockets.' /usr/sbin/chown -h "$operator" "$sockets"
fi

# A root-owned parent lets seats reach their known workspace paths without
# granting another seat permission to list or replace those directories.
if [[ -e $workspaces || -L $workspaces ]]; then
    [[ -d $workspaces && ! -L $workspaces ]] || die "workspace parent path is already occupied"
    if ((apply)); then
        [[ $(/usr/bin/stat -f '%u:%Op' "$workspaces") == "0:40711" ]] ||
            die "existing workspace parent requires root ownership and mode 0711"
        no_acl "$workspaces"
    fi
    printf '# Reuse %s after checking root ownership, mode 0711 and ACL.\n' "$workspaces"
else
    privileged 'Create the root-owned workspace namespace under /Users/Shared.' /bin/mkdir -m 0700 "$workspaces"
    privileged 'Clear inherited ACLs on the workspace namespace.' /bin/chmod -N "$workspaces"
    privileged 'Allow traversal to a known workspace without directory listing.' /bin/chmod 0711 "$workspaces"
fi

privileged 'Create the dedicated local group with the chosen unused primary GID.' \
    /usr/sbin/dseditgroup -o create -n . -i "$seat_gid" "$seat_group"
privileged 'Create the new seat user in the local directory node.' \
    /usr/bin/dscl . -create "$user_record"
privileged 'Hide the seat account from the login window.' \
    /usr/bin/dscl . -create "$user_record" IsHidden 1
privileged 'Assign the seat its dedicated primary group.' \
    /usr/bin/dscl . -create "$user_record" PrimaryGroupID "$seat_gid"
privileged 'Record the private persistent seat HOME.' \
    /usr/bin/dscl . -create "$user_record" NFSHomeDirectory "$seat_home"
privileged 'Set the seat login shell for operator-mediated interactive setup.' \
    /usr/bin/dscl . -create "$user_record" UserShell /bin/zsh
privileged 'Keep password login disabled; the operator can enter the seat using sudo.' \
    /usr/bin/dscl . -create "$user_record" Password '*'
privileged 'Create a fresh HOME accessible only to its owner.' /bin/mkdir -m 0700 "$seat_home"
privileged 'Clear inherited HOME ACLs while the directory is still owned by root.' /bin/chmod -N "$seat_home"
privileged 'Set the seat login shell umask for new workspace directories and source files.' \
    /bin/sh -c 'umask 077; printf "%s\n" "umask 0027" > "$1/.zshenv"' sh "$seat_home"
privileged 'Give the seat its private shell configuration before handing over its HOME.' \
    /usr/sbin/chown -h "$seat_uid:$seat_gid" "$seat_home/.zshenv"
privileged 'Assign the private HOME to the selected seat UID and GID.' \
    /usr/sbin/chown -h "$seat_uid:$seat_gid" "$seat_home"
privileged 'Give the prepared local seat its unused numeric UID.' \
    /usr/bin/dscl . -create "$user_record" UniqueID "$seat_uid"

privileged 'Create the separate workspace for code that the seat shares with the daemon.' /bin/mkdir -m 0700 "$workspace"
privileged 'Clear inherited ACLs on the workspace before granting seat access.' /bin/chmod -N "$workspace"
privileged 'Give workspace ownership to the seat and its dedicated group.' /usr/sbin/chown -h "$seat_uid:$seat_gid" "$workspace"
privileged 'Grant the daemon group read and traversal; inherit that group in subdirectories.' /bin/chmod 2750 "$workspace"

if ((apply)); then
    [[ $(/usr/bin/id -u "$seat") == "$seat_uid" && $(/usr/bin/id -g "$seat") == "$seat_gid" ]] ||
        die "Directory Service did not resolve the requested seat identity"
    groups=" $(/usr/bin/id -Gn "$seat") "
    [[ $groups != *' staff '* && $groups != *' admin '* && $groups != *' wheel '* ]] ||
        die "seat has unexpected group membership; inspect it before use"
    [[ $(/usr/bin/stat -f '%u:%g:%Op' "$seat_home") == "$seat_uid:$seat_gid:40700" ]] ||
        die "seat HOME ownership or mode mismatch"
    [[ $(/usr/bin/stat -f '%u:%g:%Op' "$workspace") == "$seat_uid:$seat_gid:42750" ]] ||
        die "seat workspace ownership or mode mismatch"
fi
privileged 'Allow the daemon operator to set the group of this seat socket without root.' \
    /usr/sbin/dseditgroup -o edit -n . -a "$operator" -t user "$seat_group"
if ((apply)); then
    operator_groups=" $(/usr/bin/id -Gn "$operator") "
    [[ $operator_groups == *" $seat_group "* ]] || die "operator group membership missing"
else
    privileged 'Release the root-owned allocation lock.' /bin/rmdir "$lock"
fi
printf '# After applying, start a fresh operator login and check id -G before launching the daemon.\n'
printf '# Register workspace %s; direct launchers must set umask 0027 before exec.\n' "$workspace"
