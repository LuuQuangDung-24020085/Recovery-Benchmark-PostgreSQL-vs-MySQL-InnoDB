# Separate client-only image. Does not modify the benchmark MySQL image.
FROM oraclelinux:9
RUN printf '%s\n' \
    '[mysql84-client]' \
    'name=Oracle Linux 9 MySQL 8.4 Community' \
    'baseurl=https://yum.oracle.com/repo/OracleLinux/OL9/MySQL84/community/x86_64/' \
    'enabled=1' \
    'gpgcheck=1' \
    'gpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-oracle' \
    'module_hotfixes=1' \
    > /etc/yum.repos.d/mysql84-client.repo
RUN dnf -y --setopt=install_weak_deps=False install \
      mysql-community-client-8.4.13.1-1.el9 \
    && dnf clean all \
    && command -v mysqlbinlog \
    && mysqlbinlog --version
ENTRYPOINT ["mysqlbinlog"]
