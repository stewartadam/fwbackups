configure_file(
  input: 'localedir.py.in',
  output: 'localedir.py',
  configuration: conf,
  install: true,
  install_dir: pymoduledir,
)
install_subdir('.', install_dir: pymoduledir, strip_directory: true, exclude_files: ['localedir.py.in'])
