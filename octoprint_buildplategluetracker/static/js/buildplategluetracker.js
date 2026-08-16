/* global $, ko, OctoPrint, OCTOPRINT_VIEWMODELS, PNotify, BASEURL */

$(function () {
    "use strict";

    function BuildPlateGlueTrackerViewModel(parameters) {
        var self = this;

        self.settingsViewModel = parameters[0];

        self.state = ko.observable({});
        self.plates = ko.observableArray([]);
        self.selectedPlateId = ko.observable(null);
        self.inFlight = ko.observable(null);
        self.reminder = ko.observable(null);
        self.history = ko.observableArray([]);

        self.loading = ko.observable(false);
        self.hasLoaded = ko.observable(false);
        self.commandBusy = ko.observable(null);
        self.errorMessage = ko.observable("");
        self.announcement = ko.observable("");

        self.addPlateVisible = ko.observable(false);
        self.renamePlateVisible = ko.observable(false);
        self.newPlateName = ko.observable("");
        self.renamePlateName = ko.observable("");
        self.addPlateFocus = ko.observable(false);
        self.renamePlateFocus = ko.observable(false);
        self.showAllHistory = ko.observable(false);
        self.historyPageSize = 12;

        self.thresholdSetting = ko.observable(30);
        self.warningLeadSetting = ko.observable(5);
        self.notificationsSetting = ko.observable(true);

        self._applyingState = false;
        self._settingsHydrated = false;
        self._latestRevision = -1;

        function unwrap(value) {
            return ko.unwrap ? ko.unwrap(value) : ko.utils.unwrapObservable(value);
        }

        function asArray(value) {
            return Array.isArray(value) ? value : [];
        }

        function asNumber(value, fallback) {
            var parsed = Number(unwrap(value));
            return isFinite(parsed) ? parsed : fallback;
        }

        function asInteger(value, fallback) {
            var parsed = parseInt(unwrap(value), 10);
            return isFinite(parsed) ? parsed : fallback;
        }

        function cleanText(value) {
            if (value === null || typeof value === "undefined") {
                return "";
            }
            return String(unwrap(value)).trim();
        }

        function idsEqual(left, right) {
            if (left === null || typeof left === "undefined" ||
                    right === null || typeof right === "undefined") {
                return false;
            }
            return String(unwrap(left)) === String(unwrap(right));
        }

        function normalizeSide(value, fallback) {
            var side = cleanText(value).toUpperCase();
            return side === "A" || side === "B" ? side : (fallback || "A");
        }

        function oppositeSide(side) {
            return normalizeSide(side) === "A" ? "B" : "A";
        }

        function clamp(value, minimum, maximum) {
            return Math.min(maximum, Math.max(minimum, value));
        }

        function endpoint(path) {
            var base;
            if (window.OctoPrint && typeof OctoPrint.getBlueprintUrl === "function") {
                base = OctoPrint.getBlueprintUrl("buildplategluetracker");
            } else {
                base = (typeof BASEURL !== "undefined" ? BASEURL : "/") +
                    "plugin/buildplategluetracker/";
            }
            return base.replace(/\/?$/, "/") + String(path || "").replace(/^\//, "");
        }

        function responseState(response) {
            if (response && response.state && typeof response.state === "object") {
                return response.state;
            }
            return response && typeof response === "object" ? response : null;
        }

        function requestError(xhr, fallback) {
            var body = xhr && xhr.responseJSON;
            if (body && (body.error || body.message)) {
                return cleanText(body.error || body.message);
            }
            if (xhr && xhr.status === 403) {
                return "You do not have permission to change the glue tracker.";
            }
            if (xhr && xhr.statusText && xhr.statusText !== "error") {
                return cleanText(xhr.statusText);
            }
            return fallback;
        }

        function setAnnouncement(message) {
            self.announcement("");
            window.setTimeout(function () {
                self.announcement(cleanText(message));
            }, 20);
        }

        function settingsContainer() {
            var root = self.settingsViewModel && self.settingsViewModel.settings;
            root = unwrap(root);
            var plugins = root && unwrap(root.plugins);
            return plugins && unwrap(plugins.buildplategluetracker);
        }

        function setSetting(container, key, value) {
            if (!container || typeof container[key] === "undefined") {
                return;
            }
            if (ko.isObservable(container[key])) {
                container[key](value);
            } else {
                container[key] = value;
            }
        }

        function hydrateSettings(source, force) {
            if ((!force && self._settingsHydrated) || !source) {
                return;
            }
            var threshold = asInteger(source.threshold, 30);
            var warningLead = asInteger(source.warning_lead, 5);
            var notifications = typeof source.notifications === "undefined" ?
                true : Boolean(unwrap(source.notifications));

            self.thresholdSetting(clamp(threshold, 1, 10000));
            self.warningLeadSetting(clamp(warningLead, 0, 9999));
            self.notificationsSetting(notifications);
            self._settingsHydrated = true;
        }

        function statePanePlate() {
            var current = self.inFlight() || {};
            var plateId = current.plate_id;
            var list = self.plates();
            var i;

            if (plateId !== null && typeof plateId !== "undefined") {
                for (i = 0; i < list.length; i += 1) {
                    if (idsEqual(list[i] && list[i].id, plateId)) {
                        return list[i];
                    }
                }
            }
            return self.selectedPlate();
        }

        function ensureStatePaneSummary() {
            var statePane = $("#state");
            var summary = $("#buildplategluetracker_state_summary");

            if (!statePane.length) {
                return $();
            }
            if (summary.length) {
                return summary;
            }

            summary = $(
                '<a id="buildplategluetracker_state_summary" ' +
                    'class="bgt-state-pane-summary" ' +
                    'href="#tab_plugin_buildplategluetracker" data-toggle="tab" ' +
                    'aria-label="Open Build Plate Glue Tracker">' +
                    '<span class="bgt-state-pane-heading">' +
                        '<span><i class="fas fa-layer-group" aria-hidden="true"></i> Build plate</span>' +
                        '<span class="bgt-state-pane-status">Loading</span>' +
                    '</span>' +
                    '<span class="bgt-state-pane-row">' +
                        '<span>Plate</span><strong class="bgt-state-pane-plate">Loading&hellip;</strong>' +
                    '</span>' +
                    '<span class="bgt-state-pane-row">' +
                        '<span>Side</span><strong class="bgt-state-pane-side">&mdash;</strong>' +
                    '</span>' +
                    '<span class="bgt-state-pane-row">' +
                        '<span>Glue life</span><strong class="bgt-state-pane-life">&mdash;</strong>' +
                    '</span>' +
                '</a>'
            );
            statePane.append(summary);
            return summary;
        }

        function renderStatePaneSummary() {
            var summary = ensureStatePaneSummary();
            var current = self.inFlight() || null;
            var plate = statePanePlate();
            var side;
            var sideData;
            var remaining;
            var status;
            var lifeLabel;

            if (!summary.length) {
                return;
            }
            if (!self.hasLoaded()) {
                summary.removeClass("is-ok is-warning is-due is-printing");
                return;
            }
            if (!plate) {
                summary.removeClass("is-ok is-warning is-due is-printing");
                summary.find(".bgt-state-pane-status").text("Set up");
                summary.find(".bgt-state-pane-plate").text("No plate selected");
                summary.find(".bgt-state-pane-side, .bgt-state-pane-life").text("—");
                return;
            }

            side = current ? normalizeSide(current.side || current.used_side, plate.next_side) :
                normalizeSide(plate.next_side, "A");
            sideData = (plate.sides && plate.sides[side]) || {};
            remaining = asInteger(sideData.remaining,
                asInteger(sideData.threshold, self.threshold()) -
                asInteger(sideData.cycle_count, 0));
            status = cleanText(sideData.status).toLowerCase();
            if (status !== "due" && status !== "warning") {
                status = remaining <= 0 ? "due" :
                    (remaining <= asInteger((self.state().settings || {}).warning_lead, 5) ?
                        "warning" : "ok");
            }
            lifeLabel = remaining <= 0 ?
                (remaining < 0 ? Math.abs(remaining) + " prints overdue" : "Glue due now") :
                (remaining === 1 ? "1 print remaining" : remaining + " prints remaining");

            summary.removeClass("is-ok is-warning is-due is-printing")
                .addClass("is-" + status)
                .toggleClass("is-printing", Boolean(current));
            summary.find(".bgt-state-pane-status").text(
                current ? "Printing" : (status === "due" ? "Glue due" :
                    (status === "warning" ? "Due soon" : "Ready")));
            summary.find(".bgt-state-pane-plate").text(
                cleanText(current && current.plate_name) || cleanText(plate.name) || "Unnamed plate");
            summary.find(".bgt-state-pane-side").text(
                "Side " + side + (current ? " · current" : " · next"));
            summary.find(".bgt-state-pane-life").text(lifeLabel);
        }

        self.selectedPlate = ko.computed(function () {
            var current = self.state() || {};
            var direct = current.selected_plate;
            var wanted = self.selectedPlateId();
            var list = self.plates();
            var i;

            for (i = 0; i < list.length; i += 1) {
                if (idsEqual(list[i] && list[i].id, wanted)) {
                    return list[i];
                }
            }
            if (direct && (wanted === null || idsEqual(direct.id, wanted))) {
                return direct;
            }
            return null;
        });

        self.selectedPlateName = ko.computed(function () {
            var plate = self.selectedPlate();
            return cleanText(plate && plate.name) || "Unnamed plate";
        });

        self.nextSide = ko.computed(function () {
            var plate = self.selectedPlate();
            return normalizeSide(plate && plate.next_side, "A");
        });

        self.nextSideLabel = ko.computed(function () {
            return "Side " + self.nextSide();
        });

        self.alternateNextSideLabel = ko.computed(function () {
            return "Use Side " + oppositeSide(self.nextSide()) + " instead";
        });

        self.canManage = ko.computed(function () {
            var current = self.state() || {};
            return typeof current.can_manage === "undefined" ? false : Boolean(current.can_manage);
        });

        self.trimmedNewPlateName = ko.computed(function () {
            return cleanText(self.newPlateName());
        });

        self.trimmedRenamePlateName = ko.computed(function () {
            return cleanText(self.renamePlateName());
        });

        self.threshold = ko.computed(function () {
            var plate = self.selectedPlate();
            var sides = plate && plate.sides;
            var side = sides && (sides.A || sides.B);
            var currentSettings = (self.state() || {}).settings || {};
            return Math.max(1, asInteger(side && side.threshold,
                asInteger(currentSettings.threshold, 30)));
        });

        self.sideState = function (side) {
            var plate = self.selectedPlate();
            var sides = plate && plate.sides;
            return (sides && sides[normalizeSide(side)]) || {};
        };

        self.sideCycleCount = function (side) {
            return Math.max(0, asInteger(self.sideState(side).cycle_count, 0));
        };

        self.sideLifetimeCount = function (side) {
            return Math.max(0, asInteger(self.sideState(side).lifetime_count, 0));
        };

        self.sideRemaining = function (side) {
            var sideData = self.sideState(side);
            var fallback = self.threshold() - self.sideCycleCount(side);
            return asInteger(sideData.remaining, fallback);
        };

        self.sideStatus = function (side) {
            var sideData = self.sideState(side);
            var status = cleanText(sideData.status).toLowerCase().replace(/[_\s]+/g, "-");
            if (status === "due" || status === "overdue" || status === "critical") {
                return "due";
            }
            if (status === "warning" || status === "warn" || status === "due-soon") {
                return "warning";
            }
            if (status === "fresh" || status === "ok" || status === "good") {
                return "ok";
            }

            var remaining = self.sideRemaining(side);
            var warningLead = asInteger((self.state().settings || {}).warning_lead, 5);
            if (remaining <= 0) {
                return "due";
            }
            return remaining <= warningLead ? "warning" : "ok";
        };

        self.sideStatusLabel = function (side) {
            var status = self.sideStatus(side);
            if (status === "due") {
                return "Glue due";
            }
            if (status === "warning") {
                return "Due soon";
            }
            return "Looking good";
        };

        self.sideCardClass = function (side) {
            var result = {};
            result["is-" + self.sideStatus(side)] = true;
            result["is-next"] = self.nextSide() === normalizeSide(side);
            return result;
        };

        self.sideProgress = function (side) {
            var sideData = self.sideState(side);
            var progress = asNumber(sideData.progress, NaN);
            if (!isFinite(progress)) {
                progress = (self.sideCycleCount(side) / self.threshold()) * 100;
            } else if (progress >= 0 && progress <= 1) {
                progress *= 100;
            }
            return Math.round(clamp(progress, 0, 100));
        };

        self.sideRemainingLabel = function (side) {
            var remaining = self.sideRemaining(side);
            if (remaining <= 0) {
                return Math.abs(remaining) > 0 ?
                    Math.abs(remaining) + " prints overdue" : "Glue is due now";
            }
            return remaining === 1 ? "1 print remaining" : remaining + " prints remaining";
        };

        self.nextSideGuidance = ko.computed(function () {
            var status = self.sideStatus(self.nextSide());
            if (status === "due") {
                return "Apply fresh glue before printing";
            }
            if (status === "warning") {
                return self.sideRemainingLabel(self.nextSide());
            }
            return "Ready for the next attempt";
        });

        self.inFlightTitle = ko.computed(function () {
            var current = self.inFlight() || {};
            var fileName = current.file && typeof current.file === "object" ? current.file.name : current.file;
            return cleanText(fileName || current.name || current.filename) || "Current print";
        });

        self.inFlightPlateName = ko.computed(function () {
            var current = self.inFlight() || {};
            return cleanText(current.plate_name) || self.selectedPlateName();
        });

        self.inFlightSide = ko.computed(function () {
            var current = self.inFlight() || {};
            return normalizeSide(current.side || current.used_side, self.nextSide());
        });

        self.inFlightSideLabel = ko.computed(function () {
            return "Side " + self.inFlightSide();
        });

        self.inFlightCorrectionLabel = ko.computed(function () {
            return "Use Side " + oppositeSide(self.inFlightSide());
        });

        self.reminderStatus = ko.computed(function () {
            var current = self.reminder() || {};
            var status = cleanText(current.status || current.level).toLowerCase();
            return status === "due" || status === "overdue" || status === "critical" ?
                "due" : "warning";
        });

        self.reminderClass = ko.computed(function () {
            var result = {};
            result["is-" + self.reminderStatus()] = true;
            return result;
        });

        self.reminderIcon = ko.computed(function () {
            return self.reminderStatus() === "due" ? "!" : "i";
        });

        self.reminderKicker = ko.computed(function () {
            return self.reminderStatus() === "due" ? "Maintenance due" : "Glue cycle reminder";
        });

        self.reminderTitle = ko.computed(function () {
            var current = self.reminder() || {};
            if (cleanText(current.title)) {
                return cleanText(current.title);
            }
            var side = normalizeSide(current.side || current.used_side, "A");
            var plateName = cleanText(current.plate_name) || self.selectedPlateName();
            return plateName + " — Side " + side;
        });

        self.reminderMessage = ko.computed(function () {
            var current = self.reminder() || {};
            if (cleanText(current.message || current.summary)) {
                return cleanText(current.message || current.summary);
            }
            var remaining = asInteger(current.remaining, NaN);
            if (self.reminderStatus() === "due") {
                return "This side has reached its glue-cycle limit. Apply fresh glue before using it again.";
            }
            if (isFinite(remaining) && remaining > 0) {
                return remaining === 1 ?
                    "One print remains before fresh glue is due." :
                    remaining + " prints remain before fresh glue is due.";
            }
            return "Fresh glue will be due soon on this side.";
        });

        self.reminderCanApplyGlue = ko.computed(function () {
            var current = self.reminder() || {};
            return self.canManage() && Boolean(current.side || current.used_side);
        });

        self.navbarPlateName = ko.computed(function () {
            if (!self.hasLoaded()) {
                return "Glue tracker";
            }
            return self.selectedPlate() ? self.selectedPlateName() : "No plate";
        });

        self.navbarSideLabel = ko.computed(function () {
            if (!self.hasLoaded()) {
                return "Loading…";
            }
            if (!self.selectedPlate()) {
                return "Set up a plate";
            }
            return "Next: Side " + self.nextSide();
        });

        self.navbarStatusClass = ko.computed(function () {
            var result = {};
            var status = self.selectedPlate() ? self.sideStatus(self.nextSide()) : "empty";
            result["is-" + status] = true;
            result["is-printing"] = Boolean(self.inFlight());
            return result;
        });

        self.visibleHistory = ko.computed(function () {
            var rows = self.history();
            return self.showAllHistory() ? rows : rows.slice(0, self.historyPageSize);
        });

        self.historyTimestamp = function (item) {
            item = item || {};
            return item.timestamp || item.created_at || item.ended_at || item.time || "";
        };

        self.formatTimestamp = function (value) {
            if (!value) {
                return "";
            }
            var date = new Date(value);
            if (isNaN(date.getTime())) {
                return cleanText(value);
            }
            try {
                return date.toLocaleString([], {
                    month: "short",
                    day: "numeric",
                    hour: "numeric",
                    minute: "2-digit"
                });
            } catch (ignore) {
                return date.toLocaleString();
            }
        };

        self.historySummary = function (item) {
            item = item || {};
            if (cleanText(item.summary || item.message || item.title)) {
                return cleanText(item.summary || item.message || item.title);
            }
            var action = cleanText(item.action || item.event || item.result || item.outcome)
                .toLowerCase().replace(/[_-]+/g, " ");
            var labels = {
                "print done": "Print completed",
                "print failed": "Print failed — use counted",
                "print cancelled": "Print cancelled — use counted",
                "attempt completed": "Print attempt counted",
                "glue applied": "Fresh glue applied",
                "apply glue": "Fresh glue applied",
                "adjust count": "Glue count corrected",
                "set next side": "Next side corrected",
                "plate added": "Plate added",
                "plate renamed": "Plate renamed",
                "plate archived": "Plate archived",
                "undo attempt": "Last attempt undone"
            };
            if (labels[action]) {
                return labels[action];
            }
            if (action) {
                return action.charAt(0).toUpperCase() + action.slice(1);
            }
            return cleanText(item.file || item.name) || "Tracker updated";
        };

        self.historyContext = function (item) {
            item = item || {};
            var context = [];
            var plateName = cleanText(item.plate_name || item.plate);
            var side = cleanText(item.side || item.used_side).toUpperCase();
            var file = cleanText(item.file || item.filename);
            if (plateName) {
                context.push(plateName);
            }
            if (side === "A" || side === "B") {
                context.push("Side " + side);
            }
            if (file && self.historySummary(item).indexOf(file) === -1) {
                context.push(file);
            }
            return context.join(" · ");
        };

        self.historyMarkerClass = function (item) {
            item = item || {};
            var value = cleanText(item.action || item.event || item.result || item.outcome).toLowerCase();
            var result = {};
            if (/glue/.test(value)) {
                result["is-maintenance"] = true;
            } else if (/fail|cancel|error/.test(value)) {
                result["is-warning"] = true;
            } else if (/archive|delete/.test(value)) {
                result["is-muted"] = true;
            } else {
                result["is-print"] = true;
            }
            return result;
        };

        self.clearError = function () {
            self.errorMessage("");
        };

        self.applyState = function (nextState) {
            if (!nextState || typeof nextState !== "object") {
                return;
            }

            var incomingRevision = asInteger(nextState.revision, NaN);
            if (isFinite(incomingRevision) && incomingRevision < self._latestRevision) {
                return;
            }
            if (isFinite(incomingRevision)) {
                self._latestRevision = incomingRevision;
            }

            var previousState = self.state() || {};
            if (typeof nextState.can_manage === "undefined" &&
                    typeof previousState.can_manage !== "undefined") {
                nextState = $.extend({}, nextState, {can_manage: previousState.can_manage});
            }
            self._applyingState = true;
            self.state(nextState);
            self.plates(asArray(nextState.plates));

            var selectedId = typeof nextState.selected_plate_id !== "undefined" ?
                nextState.selected_plate_id :
                (nextState.selected_plate && nextState.selected_plate.id);
            if ((selectedId === null || typeof selectedId === "undefined") && nextState.plates && nextState.plates[0]) {
                selectedId = nextState.plates[0].id;
            }
            self.selectedPlateId(selectedId);
            self.inFlight(nextState.in_flight || null);

            var reminders = asArray(nextState.reminders);
            self.reminder(nextState.reminder || reminders[0] || null);

            var activity = asArray(nextState.activity);
            var attempts = asArray(nextState.history);
            self.history(activity.length ? activity : attempts);

            hydrateSettings(nextState.settings, false);
            self.hasLoaded(true);
            self.errorMessage("");
            self._applyingState = false;
            renderStatePaneSummary();
        };

        self.refresh = function () {
            self.fetchState(true);
        };

        self.fetchState = function (announce) {
            if (self.loading()) {
                return;
            }
            self.loading(true);
            $.ajax({
                url: endpoint("state"),
                method: "GET",
                dataType: "json",
                cache: false
            }).done(function (response) {
                var next = responseState(response);
                if (next) {
                    self.applyState(next);
                    if (announce) {
                        setAnnouncement("Glue tracker refreshed.");
                    }
                } else {
                    self.errorMessage("The glue tracker returned an invalid response.");
                }
            }).fail(function (xhr) {
                self.errorMessage(requestError(xhr, "Could not load the build plate glue tracker."));
            }).always(function () {
                self.loading(false);
                self.hasLoaded(true);
            });
        };

        self.runCommand = function (command, payload, successMessage) {
            var request;
            if (self.commandBusy()) {
                return $.Deferred().reject().promise();
            }
            var body = $.extend({}, payload || {}, {command: command});
            self.commandBusy(command);
            self.errorMessage("");

            if (window.OctoPrint && typeof OctoPrint.postJson === "function") {
                request = OctoPrint.postJson(endpoint("command"), body);
            } else {
                request = $.ajax({
                    url: endpoint("command"),
                    method: "POST",
                    data: JSON.stringify(body),
                    contentType: "application/json; charset=UTF-8",
                    dataType: "json"
                });
            }
            return request.done(function (response) {
                var next = responseState(response);
                if (next) {
                    self.applyState(next);
                }
                if (successMessage) {
                    setAnnouncement(successMessage);
                }
            }).fail(function (xhr) {
                self.errorMessage(requestError(xhr, "The tracker could not save that change."));
            }).always(function () {
                self.commandBusy(null);
            });
        };

        self.selectPlate = function () {
            if (self._applyingState || self.commandBusy()) {
                return;
            }
            var plateId = self.selectedPlateId();
            var currentId = (self.state() || {}).selected_plate_id;
            if (idsEqual(plateId, currentId)) {
                return;
            }
            self.runCommand("select_plate", {plate_id: plateId}, "Active plate changed.");
        };

        self.showAddPlate = function () {
            self.renamePlateVisible(false);
            self.addPlateVisible(true);
            self.newPlateName("");
            window.setTimeout(function () { self.addPlateFocus(true); }, 0);
        };

        self.showRenamePlate = function () {
            if (!self.selectedPlate()) {
                return;
            }
            self.addPlateVisible(false);
            self.renamePlateName(self.selectedPlateName());
            self.renamePlateVisible(true);
            window.setTimeout(function () { self.renamePlateFocus(true); }, 0);
        };

        self.hidePlateForms = function () {
            self.addPlateVisible(false);
            self.renamePlateVisible(false);
            self.newPlateName("");
            self.renamePlateName("");
        };

        self.addPlate = function () {
            var name = self.trimmedNewPlateName();
            if (!name || self.commandBusy()) {
                return false;
            }
            self.runCommand("add_plate", {name: name}, name + " added.")
                .done(function () { self.hidePlateForms(); });
            return false;
        };

        self.renamePlate = function () {
            var name = self.trimmedRenamePlateName();
            var plate = self.selectedPlate();
            if (!name || !plate || self.commandBusy()) {
                return false;
            }
            self.runCommand("rename_plate", {plate_id: plate.id, name: name}, "Plate renamed to " + name + ".")
                .done(function () { self.hidePlateForms(); });
            return false;
        };

        self.archivePlate = function () {
            var plate = self.selectedPlate();
            if (!plate || self.plates().length < 2 || self.commandBusy()) {
                return;
            }
            var name = cleanText(plate.name) || "this plate";
            if (!window.confirm("Archive " + name + "? Its history will be preserved.")) {
                return;
            }
            self.runCommand("archive_plate", {plate_id: plate.id}, name + " archived.");
        };

        self.setNextSide = function (side) {
            var plate = self.selectedPlate();
            side = normalizeSide(side);
            if (!plate || self.commandBusy()) {
                return;
            }
            self.runCommand("set_next_side", {plate_id: plate.id, side: side}, "Side " + side + " is next.");
        };

        self.setAlternateNextSide = function () {
            self.setNextSide(oppositeSide(self.nextSide()));
        };

        self.applyGlue = function (side, plateId) {
            var plate = self.selectedPlate();
            plateId = typeof plateId !== "undefined" && plateId !== null ? plateId : (plate && plate.id);
            side = normalizeSide(side);
            if (plateId === null || typeof plateId === "undefined" || self.commandBusy()) {
                return;
            }
            self.runCommand("apply_glue", {plate_id: plateId, side: side}, "Fresh glue recorded for Side " + side + ".");
        };

        self.applyGlueFromReminder = function () {
            var current = self.reminder() || {};
            self.applyGlue(current.side || current.used_side, current.plate_id);
        };

        self.adjustCount = function (side, delta) {
            var plate = self.selectedPlate();
            delta = delta < 0 ? -1 : 1;
            if (!plate || self.commandBusy()) {
                return;
            }
            self.runCommand("adjust_count", {
                plate_id: plate.id,
                side: normalizeSide(side),
                delta: delta
            }, "Glue count corrected.");
        };

        self.correctInFlightSide = function () {
            var current = self.inFlight();
            if (!current || self.commandBusy()) {
                return;
            }
            var corrected = oppositeSide(current.side || current.used_side);
            var payload = {side: corrected};
            if (typeof current.plate_id !== "undefined") {
                payload.plate_id = current.plate_id;
            }
            if (current.token) {
                payload.token = current.token;
            }
            self.runCommand("correct_inflight_side", payload, "Current print corrected to Side " + corrected + ".");
        };

        self.undoLastAttempt = function () {
            if (self.commandBusy()) {
                return;
            }
            self.runCommand("undo_last_attempt", {}, "Last print attempt undone.");
        };

        self.dismissReminder = function () {
            var current = self.reminder() || {};
            var payload = {};
            var identifier = current.id || current.reminder_id || current.attempt_id || current.token;
            if (identifier) {
                payload.reminder_id = identifier;
            }
            self.runCommand("dismiss_reminder", payload, "Reminder dismissed.");
        };

        self.toggleHistory = function () {
            self.showAllHistory(!self.showAllHistory());
        };

        self.showNotification = function (notification) {
            if (!notification) {
                return;
            }
            var options;
            if (typeof notification === "string") {
                options = {title: "Build plate glue", text: notification, type: "notice"};
            } else {
                options = {
                    title: cleanText(notification.title) || "Build plate glue",
                    text: cleanText(notification.message || notification.text || notification.summary),
                    type: cleanText(notification.type || notification.level) || "notice"
                };
            }
            if (!options.text) {
                return;
            }
            setAnnouncement(options.title + ". " + options.text);

            var notificationsEnabled = (self.state().settings || {}).notifications;
            if (notificationsEnabled === false || notificationsEnabled === "false") {
                return;
            }
            if (typeof window.PNotify === "function" || typeof PNotify === "function") {
                try {
                    new PNotify(options);
                } catch (ignore) {
                    // The in-tab reminder and aria-live announcement remain available.
                }
            }
        };

        self.onDataUpdaterPluginMessage = function (plugin, data) {
            if (plugin !== "buildplategluetracker" || !data) {
                return;
            }
            if (data.type === "state" || data.state) {
                self.applyState(data.state || data);
            }
            if (data.notification) {
                self.showNotification(data.notification);
            }
        };

        self.onSettingsShown = function () {
            var source = settingsContainer();
            if (source) {
                hydrateSettings({
                    threshold: unwrap(source.threshold),
                    warning_lead: unwrap(source.warning_lead),
                    notifications: unwrap(source.notifications)
                }, true);
            } else {
                hydrateSettings((self.state() || {}).settings, true);
            }
        };

        self.onSettingsBeforeSave = function () {
            var container = settingsContainer();
            var threshold = clamp(asInteger(self.thresholdSetting(), 30), 1, 10000);
            var warningLead = clamp(asInteger(self.warningLeadSetting(), 5), 0, Math.max(0, threshold - 1));
            self.thresholdSetting(threshold);
            self.warningLeadSetting(warningLead);
            setSetting(container, "threshold", threshold);
            setSetting(container, "warning_lead", warningLead);
            setSetting(container, "notifications", Boolean(self.notificationsSetting()));
        };

        self.onStartup = function () {
            renderStatePaneSummary();
            self.fetchState(false);
        };

        self.onStartupComplete = function () {
            renderStatePaneSummary();
        };

        self.onUserLoggedIn = function () {
            self.fetchState(false);
        };

        self.onUserLoggedOut = function () {
            self.fetchState(false);
        };
    }

    OCTOPRINT_VIEWMODELS.push({
        construct: BuildPlateGlueTrackerViewModel,
        dependencies: ["settingsViewModel"],
        elements: [
            "#tab_plugin_buildplategluetracker",
            "#navbar_plugin_buildplategluetracker",
            "#settings_plugin_buildplategluetracker"
        ]
    });
});
