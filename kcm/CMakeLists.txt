cmake_minimum_required(VERSION 3.22)
project(kcm_gmh LANGUAGES CXX)

find_package(ECM 6.0 REQUIRED NO_MODULE)
set(CMAKE_MODULE_PATH ${ECM_MODULE_PATH})

include(KDEInstallDirs)
include(KDECMakeSettings)
include(KDECompilerSettings NO_POLICY_SCOPE)

find_package(Qt6 6.6 REQUIRED COMPONENTS Core Gui DBus Qml Quick)
find_package(KF6 6.0 REQUIRED COMPONENTS Config CoreAddons I18n KCMUtils)

add_definitions(-DTRANSLATION_DOMAIN=\"kcm_gmh\")

# Het schema staat in ../data, gedeeld met de Python-dienst.
configure_file(${CMAKE_CURRENT_SOURCE_DIR}/../data/gmh.kcfg ${CMAKE_CURRENT_BINARY_DIR}/gmh.kcfg COPYONLY)
configure_file(${CMAKE_CURRENT_SOURCE_DIR}/gmhsettings.kcfgc ${CMAKE_CURRENT_BINARY_DIR}/gmhsettings.kcfgc COPYONLY)

kcmutils_add_qml_kcm(kcm_gmh SOURCES
    kcm.cpp
    daemon.cpp
    enrollment.cpp
    previewitem.cpp
)
kconfig_add_kcfg_files(kcm_gmh ${CMAKE_CURRENT_BINARY_DIR}/gmhsettings.kcfgc GENERATE_MOC)

target_link_libraries(kcm_gmh PRIVATE
    Qt::DBus
    Qt::Quick
    KF6::ConfigCore
    KF6::ConfigGui
    KF6::CoreAddons
    KF6::I18n
    KF6::KCMUtilsQuick
)

ki18n_install(po)
install(FILES ${CMAKE_CURRENT_SOURCE_DIR}/../data/gmh.svg
        DESTINATION ${KDE_INSTALL_ICONDIR}/hicolor/scalable/apps)
