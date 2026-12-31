# Pre-releases are 1.2.3~b1 here and 1.2.3b1 in the name of the source archive
%global tar_version %(echo %{version} | tr -d '~')

Name:              fwbackups
Version:           1.45.0
Release:           1%{?dist}
Summary:           A feature-rich user backup program
Group:             Applications/Archiving
License:           GPLv2+
URL:               http://www.diffingo.com/oss/fwbackups/
Source0:           http://downloads.diffingo.com/fwbackups/fwbackups-%{tar_version}.tar.gz
BuildRoot:         %{_tmppath}/%{name}-%{version}-%{release}-root-%(%{__id_u} -n)
BuildArch:         noarch

BuildRequires:     python3-devel
BuildRequires:     desktop-file-utils
BuildRequires:     gettext

Requires:          /usr/bin/crontab
Requires:          tar, rsync
Requires:          gtk4, libadwaita, gobject-introspection
Requires:          hicolor-icon-theme

%description
fwbackups is a feature-rich user backup program that allows users (including
but not limited to root) to backup their files on demand or periodically via
backup sets. Each set may have different settings meaning users can backup
groups of files and folders to different destinations at different times.
Restores can be performed at any time using an existing backup from fwbackups
or from the contents of an external folder or archive.

%prep
%setup -q -n %{name}-%{tar_version}

%generate_buildrequires
%pyproject_buildrequires

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files -l %{name}

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/*.desktop

%files -f %{pyproject_files}
%doc AUTHORS ChangeLog README.md
%{_metainfodir}/*%{name}*.xml
%{_bindir}/%{name}*
%{_datadir}/icons/hicolor/*/apps/*%{name}*
%{_datadir}/applications/*%{name}*.desktop

%changelog
* Thu Dec 31 2026 Stewart Adam <s.adam at diffingo.com> - 1.45.0-1
- Update to 1.45.0

* Sat Dec 26 2026 Stewart Adam <s.adam at diffingo.com> - 1.44.2-1
- Update to 1.44.2

* Sat Dec 26 2026 Stewart Adam <s.adam at diffingo.com> - 1.44.1-1
- Update to 1.44.1

* Sat Dec 26 2026 Stewart Adam <s.adam at diffingo.com> - 1.44.0-1
- Update to 1.44.0

* Mon Jun 26 2023 Stewart Adam <s.adam at diffingo.com> - 1.43.8~rc2-1
- Update to 1.43.8-rc2

* Tue Jan 17 2023 Stewart Adam <s.adam at diffingo.com> - 1.43.8~rc1-1
- Update to 1.43.8-rc1 (GTK 4 and Python 3)

* Tue Dec 26 2017 Stewart Adam <s.adam at diffingo.com> - 1.43.7-1
- Update to 1.43.7

* Sat Jan 13 2016 Stewart Adam <s.adam at diffingo.com> - 1.43.6-1
- Update to 1.43.6

* Sat Dec 26 2015 Stewart Adam <s.adam at diffingo.com> - 1.43.5-1
- Update to 1.43.5

* Sun Dec 19 2010 Stewart Adam <s.adam at diffingo.com> 1.43.4-1
- Update to 1.43.4
